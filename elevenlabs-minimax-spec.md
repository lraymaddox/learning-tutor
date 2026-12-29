# ElevenLabs transcription and MiniMax provider choices

## Summary

Add speech-to-text without replacing existing ElevenLabs narration. Add MiniMax for lesson text, narration, transcription, illustrations, and short video clips. Keep provider and billing choices independent by use. Scope: [issue #6](https://github.com/lraymaddox/learning-tutor/issues/6).

## Product behavior

1. **Models.** Keep the existing component choices and defaults. Add a shared Transcription choice for all three audio-input workflows, an Illustration choice, and a Video choice. Keep PDF figures independent of the AI Illustration choice. Show only providers and models that support the selected use. A missing optional configuration must not block unrelated work.
2. **Tutor question.** In a completed lesson, record a short question in the browser. Let the learner stop or discard the recording. Show the provider and billing before the learner selects **Transcribe**. Put the transcript in the editable question field. Do not send a tutor question until the learner selects **Ask**. Leave typed questions available if microphone access or transcription fails.
3. **Standalone transcript.** Upload an audio file and explicitly transcribe it. Show editable text with Copy and Download as `.txt`. Do not create a lesson or retain a transcript history.
4. **Audio lesson source.** Upload an audio file, explicitly transcribe it, then review and edit the text before creating a lesson. Store only the final text as lesson source. Ground the lesson and tutor in that text, identify it as a transcript in source labels, and do not run PDF figure extraction. Keep PDF upload and link workflows unchanged.
5. **Narration and illustrations.** Keep ElevenLabs and existing narration routes. Add MiniMax speech synthesis for narrated lessons. Let the learner opt into the selected illustration provider when creating the lesson, with billing shown before submission. Preserve OpenAI as the default illustration route for existing installations, the three-attempt cap, and the board and narration if an image fails.
6. **Video.** On a completed lesson, let the learner explicitly generate one short illustrative MiniMax clip for the selected section. Show the provider, model, and billing source before submission. Display progress, success, or a recoverable failure without putting the lesson back into generation. Play the clip separately from the timed board and narration; starting clip playback pauses narration. Do not create a clip automatically or replace a successful clip in this release.

## Provider and billing contract

| Use | New choices | Initial model or catalog |
| --- | --- | --- |
| Text components | MiniMax | `MiniMax-M4`, `MiniMax-M3.1-Flash` |
| Narrator voice | MiniMax | `speech-2.8-turbo` with selectable system voice |
| Transcription | ElevenLabs, MiniMax | `scribe_v3`, `asr-1.0` |
| Illustration | MiniMax, alongside OpenAI | `MiniMax-H3-Image` |
| Video | MiniMax | `MiniMax-H3` |

- Configure MiniMax pay-as-you-go and M Plan keys separately, through Models or `MINIMAX_API_KEY` and `MINIMAX_M_PLAN_API_KEY`. An environment key overrides only the saved key of the same type. Use `ELEVENLABS_API_KEY` or the existing saved ElevenLabs credential for ElevenLabs requests. Keep credentials server-side; return only configuration status.
- Select MiniMax billing on each component or capability, not once for the app. Display **Pay as you go** or **M Plan quota or Credits**. Video requires explicitly selected **Pay as you go**, as specified by the [H3 API](https://platform.minimax.io/docs/api-reference/video-generation-v2-create). For non-video calls, use the [plan matrix](https://platform.minimax.io/docs/m-plan/intro) and [ASR documentation](https://platform.minimax.io/docs/guides/speech-to-text) for published eligibility; the provider remains authoritative for a key's tier and quota. Surface an eligibility or credit error on the chosen route. Never fall back to another credential, provider, or model.
- Save model and billing choices for queued lesson generation and its illustration attempts, without saving secrets in the lesson. Ordinary retry uses saved routing. Keep **Retry with current Models settings** an explicit change for unfinished work. Interactive tutor requests, transcription, and new on-demand clips use current settings at submission; polling an existing clip uses the original route.

## Technical design

- **Input and data.** Extend the local API and Models UI in `app/main.py` and `app/static/app.js`. Add one multipart transcription endpoint shared by the three workflows. Select the provider on the server. Validate audio format, duration, and size before sending it; clean up temporary audio on success, rejection, or cancellation. Do not fetch audio URLs or store raw audio in lesson files, settings, logs, or database rows. Show that the configured vendor receives the audio and that vendor retention terms apply.
- **Audio format and bounds.** Accept MP3, WAV, M4A and Ogg uploads. Handle supported browser microphone containers by normalizing recorded/uploaded audio to mono speech WAV on the server with the existing FFmpeg dependency. Limit microphone recordings to 60 seconds, uploaded audio to 8 minutes and 25 MiB, and the final lesson transcript to the existing source text limit. Reject over-limit, invalid, empty or silent/no-text results without truncating silently. On microphone denial or unsupported capture, keep the text field available.
- **Source.** Extend lesson creation to accept exactly one of PDF file, PDF URL, or reviewed transcript. Use the existing stored source-text field and a source-kind marker; missing marker means PDF. Keep the existing lesson and evaluation pipeline, updating PDF-specific wording on transcript lessons. Do not require a transcript to pass the PDF minimum-word check; require nonblank text within the existing character limit.
- **Provider adapters.** Extend capability routing in `app/providers.py` and keep audio/image/video request code in provider-specific modules. Use the documented [ElevenLabs Scribe](https://elevenlabs.io/docs/api-reference/speech-to-text/convert) and [MiniMax APIs](https://platform.minimax.io/docs/api-reference/api-overview). Normalize provider responses, report only actual usage fields, and make malformed responses and application-level vendor errors actionable without exposing secrets or vendor response bodies. Validate and normalize image output with the existing `app/media.py` rules. Keep the narration duration accurate across chunks; mark word timing estimated when no usable alignment is returned.
- **Clip state.** Use MiniMax asynchronous text-to-video with a prompt derived from the selected section title and narration, not the source upload. Generate a six-second 768p clip. Store the task ID, original routing, section and state separately from lesson generation status. Allow only one active or successful clip per lesson; atomically reserve before submitting so refresh and concurrent clicks cannot duplicate a paid request. Poll an accepted task after restart without creating another. An uncertain submit without a task ID stops with a warning, not an automatic new request. Allow explicit retry only after a known terminal failure. Bound the result download, validate it as MP4, fetch only from documented provider-controlled HTTPS delivery hosts without forwarding credentials, and serve the clip from the local app. Remove local clip data on lesson deletion.

## Decisions and assumptions

- Record tutor questions; upload for standalone transcripts and lesson sources. Do not keep raw audio or a transcript library. The reviewed source transcript is part of the lesson, not a separate library item.
- Generate video on demand for a completed lesson. A nonblocking, single-section clip costs less and is simpler to recover than automatic per-section video or a full lesson export.
- Choose MiniMax credentials per use. A global billing switch would prevent using M Plan for one component and pay-as-you-go for another.
- Initial model choices, recording/upload limits, one system-voice catalog, and one clip per lesson are first-release limits. No live captions, transcript timecode export, voice cloning, automatic clips, or full-lesson video export.
- Google sign-in, Gemini credentials, narration, and illustration adapters remain with [issue #5](https://github.com/lraymaddox/learning-tutor/issues/5). Coordinate the shared settings and media changes with that owner before implementation; preserve existing provider routes.

## Validation criteria

- `python -m pytest tests -q`: cover all provider operations with fixtures, including separate MiniMax key selection, quota/eligibility rejection with no fallback, invalid audio and cleanup, reviewed transcript grounding, unchanged PDF and ElevenLabs narration paths, and opt-in illustration failure without lost playback.
- Test clip submit deduplication, restart polling, terminal failure and explicit retry, safe download rejection, local playback, and deletion. Verify video failure leaves the lesson ready.
- Run `node --check app/static/app.js`, `git diff --check`, and `docker compose build`.
- Record browser video with fixture vendors: select different providers and billing choices, dictate then edit a tutor question, export a standalone transcript, build and play an audio-source lesson, and generate an on-demand clip without interrupting the lesson workflow. Show a visible vendor failure and recovery. Document live smoke steps for the two MiniMax credential types and ElevenLabs; report any credential-dependent checks not run.
