# PDF Presenter

[한국어 README](README.ko.md)

A multi-display presentation tool for PDF slides — PowerPoint's Presenter View, but for any PDF deck (LaTeX Beamer, exported Keynote/PowerPoint, lecture notes, …).

One screen shows the **presenter view** (current slide, next-slide preview, timer); the other shows the **audience view** (current slide, full screen). Point, draw and highlight on either screen — ink is mirrored live on both.

![Presenter view](docs/presenter-view.png)

![Audience view](docs/audience-view.png)

## Features

- **Presenter view** — current slide, next-slide preview, elapsed timer (auto-starts on first slide advance), wall clock
- **Audience view** — full-screen current slide; opens automatically on the secondary display when a PDF is loaded and two or more displays are connected
- **Laser pointer** — hover to point; the red dot is mirrored on the audience screen
- **Pen** — pressure-sensitive with a Windows Ink stylus (thickness follows pen pressure); flip the stylus to erase
- **Highlighter and eraser**, four ink colors (hotkeys `1`–`4`), separate color memory for pen and highlighter
- **Draw on either window** — handy for touch-screen podium displays; everything mirrors both ways
- **Speaker notes / script** — shown only in the presenter view, under the next-slide preview (see [Speaker notes](#speaker-notes))
- **Per-page annotations** — strokes stay on their page while you present; the PDF file is never modified
- **Live reload** — the PDF is not locked while open; when another program rewrites it (recompiling LaTeX, saving from an editor, cloud sync) the slides and script refresh automatically within about a second, keeping the current page, ink, timer and black-screen state
- **Black screen** (`B`), **display swap** (`F6`), presentation-remote friendly (`PgUp`/`PgDn`)

The UI language is currently Korean. Contributions (including translations) are welcome.

## Install

**Windows (portable):** download `PDF-Presenter.exe` from [Releases](../../releases) — a single self-contained file, no installation or Python required. Double-click, then `Ctrl+O` (or drag & drop a PDF onto the window or the exe).

**From source:**

```
pip install -r requirements.txt
python pdf_presenter.py [slides.pdf]
```

Developed and tested on Windows 11. The code is plain PyQt6 and should largely work on macOS/Linux, but multi-display and stylus behavior there is untested.

## Hotkeys

| Key | Action |
|---|---|
| `→` `↓` `Space` `PgDn` | Next slide (presentation remotes supported) |
| `←` `↑` `Backspace` `PgUp` | Previous slide |
| `Home` / `End` | First / last slide |
| `L` / `P` / `H` / `E` | Laser / pen / highlighter / eraser |
| `1` `2` `3` `4` | Ink color: red / blue / orange / green |
| `B` | Toggle black screen |
| `F5` | Show/hide audience view (`Esc` on the audience view hides it) |
| `F6` | Swap presenter/audience displays |
| `Ctrl+=` / `Ctrl+-` | Script font size up / down |
| `Shift+↓` / `Shift+↑` | Scroll the script |
| `Ctrl+Z` | Undo last stroke |
| `Ctrl+Delete` | Clear annotations on current page |
| `Ctrl+O` | Open PDF |

Mouse on a slide (either window): in laser mode, click = next, right-click = previous, wheel = navigate; in pen/highlighter mode, drag to draw; in eraser mode, click a stroke to remove it. All hotkeys work regardless of which window has focus.

## Speaker notes

Notes are read from the PDF itself: every **text annotation** (sticky-note comment) on a page is treated as that page's script. Nothing else is needed — if the PDF has such annotations, a script panel appears in the presenter view; if not, the panel stays hidden. The notes never appear on the audience screen, and note icons are hidden from the rendered slide.

- Paragraphs are separated by blank lines; a leading `[heading]` in a paragraph is highlighted.
- `Ctrl+=` / `Ctrl+-` change the script font size (remembered), `Shift+↓` / `Shift+↑` scroll the script.
- From LaTeX/Beamer, such annotations can be produced with e.g. the `pdfcomment` package (`\pdfcomment{...}`) or pdfpc-style notes (`\pdfpcnote{...}`); any PDF editor's "add comment" feature works too.

## Building the portable exe

```
pip install pyinstaller
python -m PyInstaller --onefile --windowed --clean --name PDF-Presenter --icon pdf_presenter.ico pdf_presenter.py
```

## License

[AGPL-3.0](LICENSE). This project depends on [PyQt6](https://riverbankcomputing.com/software/pyqt/) (GPL v3) and [PyMuPDF](https://pymupdf.readthedocs.io/) (AGPL v3), so the combined work is distributed under AGPL-3.0.
