# Redacted portfolio page

Open `redacted.html` in a browser to review the project, or open `index.html` and
select the Redacted card under UI/UX Design.

The introduction credits a class team project and Connor's role in moodboards,
UI/UX, and pixel asset creation, with a game overview, download links, and team credits.
Collaboration credits identify game design by Tyra Haugen and Mark Ariagno,
the 3D environment by Mark, Connor's visual work, and Garrett Oamek's Unity implementation.
Kristen Xu is credited as producer and background NPC sprite artist. Narrative is
credited to Kristen and Garrett in the collaboration section and closing credits.
The public page does not link to the team's Miro board; its source reference below
is retained for project documentation.
The hero uses the red Redacted wordmark with a black subtitle. The page's text
uses Oxanium from `web/fonts/`, a similar angular font with distinct lowercase
letters. KH Interference was replaced because its lowercase characters display
as capitals. Oxanium's variable font and SIL Open Font License are included.
Text on the paper background is black; captions and buttons on dark or red
backgrounds keep their light text for contrast.
The scoped `redacted.css` stylesheet defines a consistent type scale, spacing,
1280px content width, deep red accent, and shared charcoal asset displays.
A finished combat screen leads the page, followed by the combined introduction.
Section navigation provides quick access to the work. Full team role cards sit
with the closing credits so the introduction stays focused on the project.
The page uses five artwork sections:

1. Visual language: wordmarks, sticker, and circuit background.
2. Combat: build captures, HUD components, word panels, feedback icons, and effect sprite sheets.
3. Menus and progression: build captures, skill nodes, RAM panels, and menu states.
4. Concepts: title screen, combat, pause menu, and skill tree designs.
5. Pixel art: protagonist, four helmeted enemy variants, and boss sprite sheets.

## Assets

Original files stay in `assets/redacted/GD2/`. This folder is ignored by Git.
The imported `assets/redacted/UI/` and `assets/redacted/Fonts/` game folders are
also kept locally and ignored; selected public copies stay under `web/`.
Selected public exports are in `assets/redacted/web/` and are included by the
existing Pages packaging script when referenced by the page.

The `web/ui/` folder contains 29 individual PNGs copied from `GD2/EXPORTS UI/`.
These keep their original transparency and appear beside the relevant screens.

The `web/effects/` folder holds the original fight, defense, green, and status
effect PNGs. Each complete strip is displayed horizontally with crisp pixels.
The gameplay meanings of the green and purple effects still need confirmation.

The title-screen concept uses the menu animation from `GD2/start menu concept.mp4`.
Its web export is `web/videos/start-menu.mp4`, with muted autoplay, inline playback,
and looping. Clicking the preview opens a larger video viewer with native controls;
the animation continues from the same position. Closing it returns playback to the
inline preview. A separate pause button also controls the preview. The existing
static title-screen export is the poster while the video loads.

The screenshots and concepts are 1920 × 1080 WebP exports. Sprite sheets are
unmodified PNG copies, displayed as complete horizontal rows with crisp pixels.
Each sheet can also be enlarged in the image viewer. The page uses “pixel art” rather than
claiming a single sprite resolution, since the supplied sheets have varying sizes.

Build screenshot sources, listed by their filename endings:

| Public export | Original screenshot |
| --- | --- |
| `combat-overview.webp` | `00_01_31_39.Still003.png` |
| `combat-select.webp` | `00_00_32_54.Still001.png` |
| `combat-execute.webp` | `00_00_46_46.Still002.png` |
| `skill-details.webp` | `00_02_21_57.Still006.png` |
| `skill-unlocked.webp` | `00_02_41_11.Still005.png` |
| `pause-menu.webp` | `00_00_23_06.Still001.png` from the second recording |

## Next content pass

Add Connor's specific design decisions and workflow when those details are
available. The team playtest feedback is identified as team feedback, and the
proposed improvements are not presented as completed changes or individual results.
Connor confirmed that only the moodboards on the Miro board were his, the other
planning material was Tyra and Mark's, and Garrett handled all Unity implementation.

## Public project sources

- [Game page](https://haugdigity.itch.io/redacted): premise, Mariam's name, game
  structure, five-person team, Fall 2026 timeline, Unity engine, and platform links.
- [Playtest 2](https://haugdigity.itch.io/redacted/devlog/1809024/playtest-2): the
  November 19 class feedback about combination clarity and word selection, plus
  proposed tutorial, description, and healing-color improvements.
- [Shared Miro board](https://miro.com/app/live-embed/uXjVHl7VNUI=/?embedMode=view_only_without_ui&moveToViewport=-22476%2C-12370%2C46135%2C24119&embedId=667177190547):
  skill-tree visibility, adjacent-word details and effects, inspecting words,
  and adding/removing words from a deck. The page presents these as planning,
  not as verified current behavior. Contribution credits were supplied by Connor.

The itch.io pages and Miro board were read on December 12, 2026. The game page's platform download
links are used rather than linking to a specific build archive.
