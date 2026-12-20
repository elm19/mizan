# Mizan presentation

The project defence deck, built with Next.js, Tailwind CSS and [Motion](https://motion.dev).

```bash
npm install
npm run dev                      # while editing: http://localhost:3000
npm run build && npm start       # on the day: faster, and needs no internet
```

## Controls

| Key | Action |
| --- | --- |
| `→` `Space` / `←` | Next / previous slide (`Home`, `End` for first and last) |
| `T` | Show or hide the speech |
| `O` | Presenter window with timer and speech, in step with the deck |
| `F` | Full screen |
| `P` | Printable version: one slide per page with its speech, then Ctrl+P |

## Where things are

| Folder | Contents |
| --- | --- |
| `slides/` | One file per slide: its content and its speech. `index.ts` sets the order. |
| `data/` | Every charted figure. |
| `components/ui/` | Title frame, points, steps, table, screenshot, video, callout, legend. |
| `components/charts/` | Line chart, success rates with their 95 % interval (bars or columns), grouped columns, paired bars. |
| `components/diagram/` | SVG boxes, wires and the balance. |
| `components/motion/` | Reveal, wipe, count-up. `timing.ts` sets the overall pace. |
| `components/deck/` | Stage, navigation, presenter window, print view. |
| `app/globals.css` | Colours and text sizes. |

## Demo video

The last copilot slide plays `public/videos/copilote-attaques-et-signalement.mp4`. It is served as a plain file,
not bundled with the code. To change it, replace it under the same name before `npm run build`.

## Common changes

- **Edit a slide or its speech:** open its file in `slides/`.
- **Reorder or remove a slide:** move or delete its line in `slides/index.ts`. Numbering and progress follow.
- **Add a slide:** copy a file in `slides/`, give it a new `id`, and add it to `slides/index.ts`.
- **Change a result:** edit `data/` for charts. Titles and speech repeat some figures, so search for the number too.

Slides are drawn on a 1600 x 900 canvas and scaled to the screen, so sizes are in canvas pixels.
Type plain French text: curly apostrophes and non-breaking spaces are added automatically.
