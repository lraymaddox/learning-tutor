# Paper to Lesson

Turns a research paper (PDF) into a narrated lesson with a chalkboard or
whiteboard that draws in step with the audio. See `intent.md` for what it is
and `eval.md` for what "good" means.

## Run

```bash
docker compose up --build
```

Open [Learning Tutor](http://127.0.0.1:8080) in a browser on the same machine.
Docker publishes the app only on IPv4 loopback. Do not expose this single-user
installation through a reverse proxy, a tunnel, or a shared network.

Choose **Open sample lesson** for an audible whiteboard walkthrough with an
original source PDF figure and an AI-generated illustration. It needs no keys.

1. **Models**: connect an account or paste API keys and press Save. Then choose
   a provider and model for each component and save your choices.
   Or press **Use the demo provider for everything** to try the app with no
   keys: it makes placeholder lessons from the paper's own sentences, with
   silent audio.
2. **Lessons**: upload a PDF or paste an arXiv / PDF link, pick audience,
   length and board, and generate. If "review the plan" is ticked you edit and
   approve the plan before narration is written.
3. Open the lesson to play it. **Eval report** (left panel) shows the four
   gates and per-component usage.

Embedded PDF images can appear next to the board with their source page.
Turn on **Generate illustrations with OpenAI** for a lesson to request up to
three additional images. This uses the OpenAI key on the server and may incur
charges. If generation is unavailable, the narration and board still play.

Keys can also be set in a `.env` file next to `docker-compose.yml` (see
`.env.example`). Data lives in two Docker volumes: `lesson-db` (Postgres) and
`lesson-data` (audio, images, and connections). Connected credentials are stored
separately from API-key settings in `/data/connections/credentials.json` inside
the app container. The file is owner-only. Treat backups of the volume as secrets.

## Provider accounts and billing

| Models choice | Used for | Usage or charges |
| --- | --- | --- |
| ChatGPT plan | Text | Eligible ChatGPT plan usage or ChatGPT credits |
| Connected OpenRouter | Text, including available Grok models, and Eleven v3 narration | Credits on the authorized OpenRouter account |
| Direct Grok | Text | Grok developer API billing via `XAI_API_KEY` or a saved Grok key |
| OpenAI, Claude, Gemini, manual OpenRouter, ElevenLabs | Existing text or voice choices | The respective developer API key |

Connecting an account does not select it for any component or replace any
manual API key. The Claude, Gemini, and Grok choices do not use consumer
subscription allowances. Generated illustrations still use the OpenAI API key
and are separate from ChatGPT plan usage.

Use **Continue with ChatGPT** to authorize plan use or reauthorize a saved
account. Check **Manage ChatGPT usage** to see usage and limits. Use **Connect
OpenRouter** to authorize a separate inference key without pasting one.
Disconnecting OpenRouter removes that key from the app. To revoke it, use
**OpenRouter key settings**. Reconnecting creates a new key.

New lessons retain their selected models and connected accounts for background
generation. If you switch accounts or reconnect OpenRouter, a pending lesson
does not silently use the new account. **Retry with current Models settings**
explicitly applies the new selections to unfinished work. The interactive tutor
uses current settings when you ask a question.

### Live provider smoke check

Use a short, non-sensitive PDF and accept that these checks may incur charges.
Start by selecting the demo provider for all components. Then test one route at
a time:

1. Sign in with an eligible ChatGPT account, approve plan use, select **Using
   ChatGPT plan** and a listed model for **Paper reader**, then generate a lesson.
   Confirm the text returned and check ChatGPT usage.
2. Authorize OpenRouter, select **Connected OpenRouter** and a listed voice for
   **Narrator voice**, then generate another lesson and listen to it. Check
   OpenRouter activity for the connected key.
3. Save a Grok developer key, choose **Direct Grok** and a listed text model for
   **Paper reader**, then generate a lesson and verify Grok developer usage.

## How it is built

| Path | What |
|---|---|
| `app/agents.py` | Orchestrator and the three specialists (lesson planner, narrator, board artist) |
| `app/evals.py` | Judge and tutor agents, the eval report, offline eval CLI |
| `app/board.py`, `app/media.py` | Board timing and checks, PDF image extraction and illustration selection |
| `app/providers.py` | Text, voice, and optional OpenAI image generation |
| `app/mock.py` | The no-key demo provider |
| `app/main.py` | HTTP API |
| `app/static/` | Browser player, plan review, report, model settings |

The orchestrator is code, not a model: it runs each specialist, checks the
result against the gates, sends failures back with the exact problems (two
redo rounds each), and flags whatever still fails. Each finished step is saved
to Postgres, so a restart resumes where it stopped.

## Eval

Every lesson gets a report automatically. To re-judge a finished lesson from
scratch and run the 10-question tutor set (written for "Attention Is All You
Need"):

```bash
docker compose exec app python -m app.evals <lesson-id> --tutor
```

Gate 4's multi-run checks are manual: generate the test paper three times,
restart the app container mid-run (`docker compose restart app`), and repeat
with a second provider on each component.

## Tests

Install FFmpeg for the OpenRouter narration test. The Docker image includes it.

```bash
pip install -r requirements.txt && python -m pytest tests -q
```
