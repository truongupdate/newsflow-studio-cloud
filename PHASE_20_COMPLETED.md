# Phase 20 Completed — Content Studio UI & Wiring

**Completed:** 2026-06-01

## Summary
The Content Studio gives the article → script → assets → draft flow its own home,
distinct from the legacy social composer. `ContentStudioService` lists articles
eligible for video production (status `EXTRACTED` / `APPROVED_FOR_RENDER`),
generates A/B script variants via the chosen AI provider (resolved from the
multi-model `ProviderRegistry`), selects visuals through `VisualService`, and
persists a draft `Video` linking the article, the chosen script (resolved from the
variant version), and a template — making it available to the Video Studio queue.
`ContentStudioPage` presents this as three columns (article picker with search,
script panel with length + provider/model + variant list, asset panel with fetch
visuals + origin badges + template selector + "Create video draft"), running all
generation on background `AsyncWorker`s so the UI never blocks and surfacing errors
via toasts.

Navigation was split to remove the prior naming collision: a new `content_studio`
item ("Content Studio" / "Studio nội dung") was added, and the existing `composer`
item was relabeled to "Composer" / "Soạn bài đăng" — the legacy social composer page is
retained, only renamed (Req 19.7). `bootstrap` now constructs and wires the AI
registry, `VisualService`, the MoviePy render backend + `RenderService`,
`VideoPipelineService`, and `ContentStudioService`; a created draft navigates to
and refreshes the Video Studio queue.

## Files created / changed (full paths)

### Content Studio service + page
- `app/services/content_studio_service.py` — `ContentStudioService`,
  `EligibleArticle`/`ScriptVariant` DTOs, and the article/script/video ports.
- `app/ui/pages/content_studio.py` — `ContentStudioPage`.

### Navigation + i18n
- `app/ui/windows/navigation.py` — added `content_studio`, relabeled `composer`,
  renumbered indices.
- `app/ui/widgets/sidebar.py` — added the `content_studio` nav icon mapping.
- `app/ui/main_window.py` — registered the `ContentStudioPage` factory.
- `app/locales/en.json`, `app/locales/vi.json` — relabeled `sidebar.composer`,
  added `sidebar.content_studio` and the `content_studio.*` block.

### Wiring
- `app/bootstrap.py` — `_wire_content_video_services` builds the visual/render/
  pipeline/content-studio services; `wire_pages` attaches the service to the page
  (with provider names) and connects "draft created" → Video Studio refresh.

### Tests
- `tests/unit/test_content_studio_service.py` (6 tests).
- `tests/unit/test_content_studio_page.py` (5 tests).
- `tests/unit/test_ui_widgets.py` — expanded the nav-keys assertion.
- `tests/unit/test_ui_pages.py` — extended the settings `_apply_settings` fixture
  data with the AI/auto-content keys.

## Test results
- Content Studio service tests: **6 passed**.
- Content Studio page tests: **5 passed**.
- UI page + widget tests: **63 + (nav)** passed.
- `bootstrap` + `main_window` tests: **20 passed** (Content Studio wired; nav has
  both `content_studio` and `composer`).
- Full unit suite: **977 passed, 1 skipped** (gated MoviePy render integration).
- ruff: clean on all Phase-20 files.
- mypy `--strict`: clean on `app/services/content_studio_service.py`,
  `app/ui/pages/content_studio.py`, and `app/bootstrap.py` (residual errors are
  the pre-existing `app/core/logging.py` / `app/ui/widgets/status_bar.py`
  environment/stub issues, out of scope).

## Requirements satisfied
- Req 19.1 — eligible articles (`EXTRACTED` / `APPROVED_FOR_RENDER`) listed with
  search.
- Req 19.2 — at least 3 distinct script variants generated on a background worker
  for the selected article + length + provider/model.
- Req 19.3 — each variant's hook/body/ending/title/caption/hashtags/keywords are
  displayed and individually selectable.
- Req 19.4 — visuals selected via the `VisualService` priority pipeline and shown
  with their origin (article/ai/stock).
- Req 19.5 — confirming a script + assets persists a draft `Video` available to the
  Video Studio queue.
- Req 19.6 — generation shows progress and surfaces errors via toasts without
  crashing.
- Req 19.7 — the legacy social composer is retained and relocated/renamed in navigation;
  Content Studio is a separate surface.
- Req 20.1 / 20.7 — the draft feeds `VideoPipelineService`; "draft created"
  navigates to and refreshes the Video Studio queue.

## Known limitations
- **Draft creation does not yet snapshot the selected visuals onto the video.**
  Visuals are persisted as article assets by `fetch_visuals`; the pipeline
  re-gathers them from the article at render time. Per-draft visual pinning is a
  future enhancement.
- **Provider list reflects configured providers only.** If no AI key is configured
  the provider selector is empty and generation surfaces the "configure a provider"
  message.
- **Script resolution keys on variant version.** `create_draft` resolves the
  persisted script id from the article's scripts by version; if scripts are
  regenerated between selection and draft creation the latest matching version is
  used.

## Environment notes
- The 3 intermittent failures previously observed in `test_ai_content_studio_page.py`
  (a separate, concurrently-developed workstream not modified in this feature) were
  confirmed to be a pre-existing full-suite ordering/timing flake: those tests pass
  in isolation and the full unit suite passed **977/1 skipped** on a clean run.
- No git repository is initialized in the workspace, so the commit doc records the
  intended commit rather than a created one.

## Feature complete
Phases 17–20 deliver the end-to-end "content → TikTok-style vertical video with
multi-model AI" capability: choose an article in the Content Studio, generate a
script with OpenAI/Gemini/Claude (with fallback), fetch visuals, create a draft,
and render a 9:16 MP4 in the Video Studio.
