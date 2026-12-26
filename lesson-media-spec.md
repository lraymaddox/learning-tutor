# Guided lesson media

Tracked in [issue #1](https://github.com/lraymaddox/learning-tutor/issues/1).

## First release

1. Start with a PDF upload or an arXiv/direct PDF link. Keep the existing audience, lesson length, board style, and optional plan review. Do not add topic-only input: the narrator, quiz, and tutor use the paper as their source.
2. Play the lesson as an animated whiteboard in the browser, with spoken narration and a seekable transcript. Keep chalkboard as an option. Board diagrams still draw in steps. Pausing freezes the lesson visuals; seeking restores the same visuals as playing to that point.
3. Show supporting images beside the board at their narration cue. Keep them visible until the next image cue or section change. Label images extracted from the PDF with their page number and label generated images “AI-generated illustration.” Keep diagrams as the primary visual; images must not cover them.
4. Use source images when the PDF contains suitable embedded raster images. Use generation only when the learner selects it for that lesson. A missing or failed image never blocks playback; show a notice if the learner requested generation and it is unavailable.
5. Offer a short, prebuilt example from the Lessons page. It plays audible narration and shows all three visual types without API keys, a PDF upload, or a provider request. Label the example and its media as sample content.

## Implementation

- **Source images:** Extend PDF ingestion to extract embedded raster images with the existing PDF library, not whole-page screenshots. Keep at most eight unique candidates from the first 30 pages. Normalize to PNG or JPEG; skip undecodable images, images under 160 pixels on either side, images over 12 megapixels, and encoded images over 2 MiB. Give each asset a server-issued ID and page number. Do not send the PDF image bytes to a model.
- **Timing and selection:** Keep the vector cue schema and word-based timestamps in `app/board.py`. Extend narration cues with an optional image reference: a known source asset ID or a short concept description for a generated illustration. Give the narrator source asset IDs and page numbers with the corresponding page text, within the existing paper input budget. Use at most one source image and one generated image per section. Ignore unknown references. Store image metadata separately from vectors, and attach it to the cue time after narration alignment. Include nonempty alt text for each image.
- **Generation:** Add an unchecked “Generate illustrations with OpenAI” option. Reuse the existing server-side OpenAI key and use `gpt-image-1` to request one illustration per selected cue, at most three per lesson in section order. Do not retry an image request after an uncertain response. Send the concept description, not the PDF or its images. Do not ask the image model to recreate figures, add factual labels, or act as a source. When the key is missing, a request fails, or generation yields no usable image, keep the narration and board and show a non-blocking notice.
- **Storage and playback:** Store validated image assets in the existing lesson data volume under the lesson ID. Serve them through a lesson-scoped endpoint with server-issued filenames. Delete assets with the lesson. Checkpoint image results or failures with the existing resumable lesson state; skip completed requests on resume. Treat absent image metadata as an empty list so existing lessons still play. Use the same audio clock for image changes, transcript highlighting, and board animation.
- **Example:** Check in a short original sample with recorded speech, a diagram, an image from an included original PDF, and a labeled generated image. Use the existing player with local sample assets rather than introducing a second timeline. Keep the sample independent from the silent PDF demo provider.

## Decisions and limits

- “Video” means in-browser whiteboard playback. Export, avatars, and a separate video pipeline are out of scope.
- Delegated choice: Retain PDF input and use it for source attribution. Vector-only PDF figures and scanned-page image recovery are out of scope; the board still draws diagrams when no embedded image qualifies.
- Proposed default for approval: Use PDF figures by default. Generated images cost an API call and can be inaccurate, so they are opt-in and labeled. This release supports one image provider and does not require it for playback.

## Validation

- Run `python -m pytest tests -q`. Add coverage for valid source image extraction and rejection, cue association and missing assets, opt-in call limits and failure fallback, and loading a pre-update lesson without image metadata. Stub provider responses in automated tests.
- Start the app with `docker compose up --build`. Generate a lesson from a fixture PDF containing an eligible raster figure. Verify that the figure has a page label, that a generated illustration has its own label when generation is available, and that neither can obscure the board. Exercise a failed image request and confirm that the lesson remains playable.
- Record the key-free example in the browser: start narration, show the board drawing and both image labels, seek backward and forward, and confirm that the images and transcript follow the narration. Do not expose credentials in the capture.
