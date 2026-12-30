# Chapter playback and on-board illustrations

## Summary

Let learners choose a chapter before opening the player, then navigate a marked timeline without losing narration, board, or transcript sync. Continue from chapter 1 into chapter 2 without a quiz intermission. Put generated illustrations inside the board during Draw Along. See [issue #11](https://github.com/lraymaddox/learning-tutor/issues/11).

## Product behavior

1. Open a ready lesson or the sample to see its title, objectives, and numbered chapters. Each chapter shows its title and start time on the lesson timeline. Selecting a chapter opens the player at its start, paused. The player links back to the overview. Pending, failed, plan-review, and evaluation-report views remain unchanged.
2. Mark every chapter start on the whole-lesson seek bar. Identify the current chapter without relying on color alone. Pointer and keyboard users can jump to any chapter and identify its title and start time. Keep the existing continuous seek control and elapsed/total time. A jump within the player preserves its paused or playing state.
3. At the natural end of chapter 1, start chapter 2 at its beginning even when a first-chapter quiz exists. Keep that quiz available under the Quiz tab when chapter 1 is selected. Keep the existing check-in and Continue behavior after later chapters. End narration at the end of the lesson; do not restart or advance to another lesson. If a lesson has only one chapter, end normally.
4. In Draw Along, reveal generated art at its narration cue inside the Chalkboard or Whiteboard. Keep the drawing readable in a separate area inside the same frame; never draw the image over the strokes. Use the same cue when playing and seeking. Hide the art when seeking before its cue or moving to a chapter without it. Keep the “AI-generated illustration” label and alternative text. A missing image must not stop playback. At narrow widths, stack the drawing and art inside the frame instead of pushing the art back out into a thumbnail card.
5. Keep source PDF figures in the timed side card with page attribution. Keep the existing side-card treatment for generated art in Full Board mode. The Ask drawing must remain readable and not show stale art from a different chapter.

## Technical design

- Use the existing lesson sections and audio durations to drive the overview, timeline markers, and player. Keep the current per-chapter audio assets and board cue times. Do not add a database migration, regenerate assets, or add provider calls.
- Give ready lessons and the sample an overview entry route and an addressable chapter player route. Existing lesson links open the overview. Keep in-player chapter navigation within the player so it preserves playback speed, board theme, and quiz state. Handle an invalid chapter address by showing the overview.
- Use one chapter-transition path for marker jumps and automatic advancement. Keep the active chapter, global seek time, local audio time, transcript, and drawing in sync when audio metadata arrives or when a learner seeks across a boundary. Keep quiz selection tied to the current chapter.
- Place the generated illustration in a dedicated area within the board frame. Give the vector drawing its own viewport and preserve its aspect ratio. Reserve the art area for a Draw Along chapter with a generated cue so the drawing does not jump when the image appears. Leave the drawing full-size in chapters without generated art. Continue to honor image cue order and preserve the existing source attribution and missing-image fallback.

## Decisions and assumptions

- The requester chose: “Keep playing through chapter 1 into the next chapter”; “Separate overview page with objectives and chapter timestamps, plus markers in the player”; and “[AI illustrations] in a reserved area inside the board without covering strokes.”
- An in-player chapter drawer would avoid a separate route but would not provide the requested overview. Full-board illustration slides would give art more space but would hide the drawing. Reuse the existing chapters and images so the change applies to existing lessons without generation or model charges.
- Interpret the chapter 1 decision narrowly. Preserve later quiz pauses; keep chapter 1 questions available for voluntary review. Start from the overview paused to avoid unrequested audio playback.

## Out of scope

- Provider, authentication, clip-generation, and lesson-generation changes. Gemini and Ollama Cloud remain separate.
- Persistent playback progress, changes to quiz generation, and exporting a lesson as a video.

## Validation criteria

- Add targeted automated coverage for cumulative chapter offsets, cross-chapter seeks, and end behavior: chapter 1 with a quiz advances, a later chapter with a quiz still offers Continue, a later chapter without a quiz advances, and the last chapter stops. Include a single-chapter case if it follows a distinct transition path.
- Run `node --check app/static/app.js`, the relevant frontend tests, `python -m pytest tests -q`, and `docker compose build`. Run `git diff --check` on the final diff.
- Record a browser walkthrough with the sample and a generated lesson fixture. Open the overview; select a non-first chapter; jump by pointer and keyboard using the player controls; verify time, drawing, and transcript match the selected chapter. Show chapter 1 advancing with a quiz in a fixture, a later quiz and Continue, and the final stop.
- In the same browser verification, play or seek before and after a generated cue on both surfaces and at a narrow viewport. Show that the art appears inside the frame without covering strokes, that source PDF attribution and Full Board still work, and that playback continues with no art or a missing image.
