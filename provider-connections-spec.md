# Local model connections

Tracked in [issue #3](https://github.com/lraymaddox/learning-tutor/issues/3).

## First release

Choose the text provider for each existing text component and the narration provider separately in **Models**. Show the source of usage or charges next to each new choice. Connecting an account must not change any selected provider or replace a saved API key.

| Choice | Lesson text | Narration | Usage |
| --- | --- | --- | --- |
| ChatGPT plan | Yes | No | Eligible ChatGPT plan usage or ChatGPT credits |
| Connected OpenRouter | Yes, including available Grok models | Yes | The connected account's OpenRouter credits |
| Direct Grok | Yes | No | Grok developer API billing |

- **Continue with ChatGPT** opens OpenAI's consent flow. Show the active account, an account picker for saved registrations, and a sign-out action. Show **Using ChatGPT plan** when selected and link to ChatGPT usage settings. If the grant or model is unavailable, explain how to reconnect, select another model, or manage usage.
- **Connect OpenRouter** opens OpenRouter's authorization page without requiring key paste. Provide a disconnect action and link to the user's OpenRouter key settings for revocation. Show missing or exhausted credentials and direct the user to reconnect or manage credits as applicable.
- Keep the existing OpenAI, Claude, Gemini, and manual OpenRouter API-key choices. Do not claim Claude, Gemini, or Grok consumer-plan coverage. Do not change the sample, extracted PDF figures, generated illustration settings, or existing narration providers.
- A missing, invalid, or exhausted credential must not switch the user to another account, provider, or billing source. Preserve completed stage output on a provider error; use the existing lesson failure and resume flow for unfinished work.

## Technical design

- **Local boundary:** Publish the Docker app port on IPv4 loopback only, and document `http://127.0.0.1:8080` as the canonical URL. Use fixed callback paths on that origin and do not derive OAuth redirect URIs from request headers. Only enable account-connection flows for that local browser origin. Validate the local host and exact origin for connection mutations; bind callbacks to the initiating browser with an HttpOnly, SameSite=Lax cookie and expiring, single-use server-side state. Do not expose the app through a proxy, tunnel, or shared network. Disable callback query logging and redirect to a clean Models URL after handling the result.
- **Credentials:** Keep connected credentials in owner-only, atomically updated files in the persistent app data volume, separate from general settings and lesson assets. Keep all tokens, generated keys, and callback codes out of API responses, browser storage, and logs. Status endpoints return display metadata and availability only. Do not bind a queued or resumed job to a different connected account because the active account changed; require an explicit restart of unfinished work with the new selection.
- **ChatGPT:** Use OpenAI's [local registration](https://developers.openai.com/siwc/token-sharing-open-source/sign-in), [session management](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions), and [inference](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference) contracts. Persist a stable installation host ID. Keep each issued client ID with its verified registration and use it for reauthorization. Verify OIDC identity and the granted plan-use scopes before activating a connection. Serialize rotating-token refresh per registration. On sign-out, stop inference and attempt remote revocation; clear local tokens even if revocation fails, and report that it was not confirmed. List visible models for the selected account. Use streaming Responses with `store: false`; use `instructions`, not a system-role item. Accept text only after explicit stream completion; handle failed, incomplete, or truncated streams as provider errors. Do not use Codex CLI credentials or the existing OpenAI API key for this route.
- **OpenRouter:** Use the documented [OAuth PKCE](https://openrouter.ai/docs/guides/overview/auth/oauth) flow and exchange the code on the server. Store the issued inference key separately from the environment and manually saved keys. Validate a successful callback before replacing a connected key; cancellation, denial, or a failed callback leaves the previous connection intact. Disconnect removes the local key and does not claim vendor-side revocation. Use the existing chat-completions adapter and usage reporting with the connected key when explicitly selected. Narration uses the [speech API](https://openrouter.ai/docs/guides/overview/multimodal/tts), with the `elevenlabs/eleven-v3` model and its published built-in voices in the existing voice picker. Request MP3 and reuse measured duration, estimated word timing, and the existing player. Chunk without dropping text, including when a sentence exceeds the provider limit. Do not introduce cloning, audio uploads, or another media store.
- **Direct Grok:** Accept an `XAI_API_KEY` environment value or a saved Grok API key, following the app's existing precedence. List compatible text models through the [Grok API](https://docs.grok.com/developers/rest-api-reference/inference) language-model catalog and use its chat completions route. Keep this separate from OpenRouter credentials and billing.

## Decisions and limits

- The requester chose local installation, both account connections, and both Grok text routes. They chose voice over illustrations for the connected OpenRouter account and asked to keep direct Grok text-only.
- Keep existing selectors and add an explicit connected OpenRouter choice rather than silently replacing the existing OpenRouter key. Start with one documented speech model to keep voice compatibility predictable. Keep ordinary developer API calls separate from ChatGPT plan usage.
- Treat the installation as single-user and require the browser to run on the same machine. Public hosting, per-user app accounts, consumer subscription credential reuse, new image providers, and new video features are out of scope.

## Validation

- Run `python -m pytest tests -q` with stubbed vendors. Test valid connection, cancellation, wrong or replayed state, rejected ChatGPT identity or scope, refresh and sign-out, rejected nonlocal requests, restart persistence, and redaction of credentials. With both key types present, assert the selected route is used, including for failure and resume.
- Test model listing and successful and failed completions for all three text routes, including an interrupted Responses stream. Test OpenRouter MP3 narration with an audible fixture, voice selection, long-input chunking, timing, and insufficient credits. Assert existing configured providers and illustration generation remain unchanged.
- Build the container and record the Models flow with the running local app and stubbed vendors: connect both accounts, select a Grok text model and OpenRouter voice, generate and play a PDF lesson, and show an actionable error without a fallback charge. Keep all secrets out of the recording.
- Document a separate live smoke check for an eligible account holder: approve ChatGPT plan use and generate text, authorize OpenRouter and play narration, and generate text using a direct Grok key. Do not claim live provider or billing verification from stubs.
