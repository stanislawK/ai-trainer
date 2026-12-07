# Local Design Studio Mocks

Committed, zero-CDN HTML mocks authored for the local Design Studio (ADR-0019). They compile against the app's own `theme.css` and `glass.css` tokens and use the app's vendored Lucide SVGs — no external CDNs, no React runtime, and no Node.

## Running the studio

```bash
make design-studio       # compiles .designs/_build/studio.css and serves http://127.0.0.1:8010/
make design-studio-css   # rebuilds .designs/_build/studio.css only (after adding new Tailwind utilities)
```

## Authoring a mock

Create `docs/design/mocks/<feature>.html` loading `/studio.css` and `/mocks/studio-shell.js`:

```html
<!doctype html>
<html lang="en" data-theme="trainer-dark">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Feature Mock · ai-trainer</title>
  <link rel="stylesheet" href="/studio.css">
  <script src="/mocks/studio-shell.js" defer></script>
</head>
<body class="wallpaper min-h-screen p-6 text-base-content">
  <main class="mx-auto flex flex-wrap items-start gap-8">
    <!-- Mobile frame (390x844) -->
    <section
      data-screen-label="Feature — Mobile"
      data-theme="trainer-dark"
      class="wallpaper relative w-[390px] min-h-[844px] overflow-hidden rounded-3xl p-4"
    >
      <div class="mat-content rounded-3xl p-5">
        <div class="flex items-center gap-2 text-base font-semibold">
          <studio-icon name="dumbbell" class="size-5 text-primary"></studio-icon>
          <span>Example card</span>
        </div>
        <button type="button" class="lg lg-tinted lg-sm mt-4">Confirm</button>
      </div>
    </section>

    <!-- Desktop frame (1440x900) -->
    <section
      data-screen-label="Feature — Desktop"
      data-theme="trainer-dark"
      class="wallpaper relative w-[1440px] min-h-[900px] overflow-hidden rounded-3xl p-6"
    >
      <!-- desktop layout -->
    </section>
  </main>
</body>
</html>
```

## Conventions

- **Zero CDN:** load styles only from `/studio.css`, scripts from `/mocks/studio-shell.js`, and icons from `/static/icons/lucide/<name>.svg` via `<studio-icon name="…" class="size-5">`.
- **Icons:** `<studio-icon>` mirrors the Jinja `icon()` macro (`stroke-width="1.75"`, `stroke="currentColor"`, `fill="none"`). Only use icons vendored in `src/ai_trainer/web/static/icons/lucide/` (or vendor a new one when implementing the ticket).
- **Framing:** label every reviewable viewport frame with `data-screen-label="…"` and size mobile frames to `390×844` and desktop frames to `1440×900` so Playwright parity captures target them directly.
- **Themes:** `studio-shell.js` defaults to `trainer-dark`, renders a floating **Theme: Dark / Light** switcher, and honors `?theme=trainer-dark` or `?theme=trainer-light` (aliases: `dark`, `light`). Pass `?chrome=0` when capturing clean parity screenshots without the floating button.
- **Liquid Glass v4 rules:** content sits on `mat-content`, interactive controls use `lg lg-clear` / `lg lg-tinted` / `lg lg-ghost`, floating chrome uses `lgs` (always with `relative` or `absolute`), and never stack glass on glass (ADR-0019).
