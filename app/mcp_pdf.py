"""One bounded, offline PDF parser process per accepted input."""
import ctypes
import errno
import resource
import sys

from .lesson_sources import MIN_PDF_WORDS, PAPER_LIMIT, pdf_reader

MAX_PDF_BYTES = 8 * 1024 * 1024
PARSE_SECONDS = 15


def restrict_parser():
    memory = 256 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    seccomp = ctypes.CDLL("libseccomp.so.2")
    seccomp.seccomp_init.argtypes = [ctypes.c_uint32]
    seccomp.seccomp_init.restype = ctypes.c_void_p
    seccomp.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    seccomp.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    seccomp.seccomp_load.argtypes = [ctypes.c_void_p]
    seccomp.seccomp_release.argtypes = [ctypes.c_void_p]
    allow, deny = 0x7FFF0000, 0x00050000 | errno.EPERM
    ctx = seccomp.seccomp_init(allow)
    if not ctx:
        raise RuntimeError("Could not initialize PDF parser isolation.")
    try:
        # The parent passes only pipes. Block creation of new sockets and processes.
        for name in (b"socket", b"socketpair", b"io_uring_setup", b"clone", b"clone3", b"fork", b"vfork"):
            number = seccomp.seccomp_syscall_resolve_name(name)
            if number >= 0 and seccomp.seccomp_rule_add(ctx, deny, number, 0) != 0:
                raise RuntimeError("Could not configure PDF parser isolation.")
        if seccomp.seccomp_load(ctx) != 0:
            raise RuntimeError("Could not enable PDF parser isolation.")
    finally:
        seccomp.seccomp_release(ctx)


def extract_text(data):
    if not data.startswith(b"%PDF-") or len(data) > MAX_PDF_BYTES:
        return None
    reader = pdf_reader(data)
    if reader.is_encrypted:
        return None
    parts, chars = [], 0
    for page in reader.pages:
        text = (page.extract_text() or "").replace("\0", "")
        chars += len(text) + (2 if parts else 0)
        if chars > PAPER_LIMIT:
            return None
        parts.append(text)
    text = "\n\n".join(parts).strip()
    return text if len(text.split()) >= MIN_PDF_WORDS else None


def main():
    restrict_parser()
    text = extract_text(sys.stdin.buffer.read(MAX_PDF_BYTES + 1))
    if not text:
        return 1
    sys.stdout.buffer.write(text.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
