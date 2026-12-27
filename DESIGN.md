# Syncslop design

Open the app to answer three questions. Is sync healthy? Which folder or device needs me? What can I do about it?

The look: big type, plain lists, one floating glass dock. Calm surfaces, Apple-style hierarchy, no cards.

## Rules

Every screen must pass these. `python3 tools/check_design.py` checks the Android Java and `peer_dashboard.css`; review the rest by hand.

Units stay per platform: Android uses dp for size and sp for text, the dashboard uses CSS px. Use the same numbers on both, never convert between them.

| Rule | Value | Applies to | Source |
| --- | --- | --- | --- |
| Tap target | ≥ 48 × 48 dp / px, measured on the whole clickable view including padding, not the icon | Every button, row, tab, toggle and link | [Android accessibility](https://developer.android.com/guide/topics/ui/accessibility/apps) |
| Spacing | Padding, margin and gap use only 0, 2, 4, 6, 8, 12, 16, 20, 24, 32, 40, 48, 64, 80. 1 is allowed for hairlines and visually hidden text | All spacing. Not component sizes (icons, control heights) or system insets | [Atlassian spacing](https://atlassian.design/foundations/spacing/) |
| Spacing ranges | 0–8 inside compact pieces (icon to text, input padding). 12–24 between components and rows. 32–80 for page layout | Choosing a value | Atlassian spacing |
| Type sizes | 13, 15, 17, 20, 28, 56, 72 sp / px only. Roles below | All text | This document |
| Type scaling | Android text in sp, never dp. Layouts stay usable at 200 % system font scale: titles wrap, rows grow, nothing clips | Android | Android accessibility |
| Text contrast | ≥ 4.5:1 against its background, all sizes | Every ink, muted and accent token, both themes, all accents | [WCAG 2.2 1.4.3](https://www.w3.org/TR/WCAG22/#contrast-minimum) |
| Non-text contrast | ≥ 3:1 for input borders, focus rings, switch tracks and icons a person needs to find a control | Controls and their states | [WCAG 2.2 1.4.11](https://www.w3.org/TR/WCAG22/#non-text-contrast) |
| Colors | Only the theme tokens below, plus ink or accent at the stated alphas. No new hex values in screens | Android and CSS | This document |
| No cards | Content never sits in a filled or shadowed box. Group with a section label, whitespace and 1 dp hairlines | Every list and screen | This document |
| Progress | The big number and the bar show the total. The current file and its % go in the text line. One file: both are the same number | App, notification, status chip | This document |

## Color

Each theme has paper, ink, muted and one accent. Status uses words and shapes, never color alone.

| Token | Light | Dark |
| --- | --- | --- |
| Paper | #FAFBFC | #000000 |
| Ink | #18202A | #EDF0F3 |
| Muted | #52606D | #ABB4BD |
| Accent, blue | #2862B5 | #9BBEFF |
| Accent, plum | #6F489C | #D0B2F5 |
| Accent, copper | #9A4C31 | #FFB59A |
| Hairline | ink at 8 % | white at 10 % |
| Progress track | accent at 14 % | accent at 14 % |

Keep the app icon: two white circles on #2862B5. Higher text contrast makes muted text ink.

## Type

The system sans serif, so Android shows Roboto and the dashboard shows the platform face.

| Size | Weight | Role |
| --- | --- | --- |
| 72 | 800, tracking −2.4 | Hero number while transferring (64%) |
| 56 | 800, tracking −1.6 | Page title, top-level status ("In sync.") |
| 28 | 800 | Inline numbers in detail screens |
| 20 | 600, tracking −0.3 | Row titles: folder, device, file, setting |
| 17 | 400–600 | Body, buttons, summaries |
| 15 | 400 | Row details, timestamps, values |
| 13 | 600, uppercase, tracking +0.6 | Section labels |

Larger small text raises 13 to 15 and 15 to 17. Numbers that change use tabular figures.

## Layout

- 24 dp side padding for content. Top padding is the status bar inset plus 24.
- 40 dp between sections. Rows have 16 dp vertical padding and a hairline under them.
- A row is a name on the left and its state on the right, with an optional detail line under it. Tapping a row opens its detail.
- Primary actions are 48 dp pills: ink fill for the main one, a 1 dp ink-16 % outline for the rest. Destructive actions are quiet text links with a line that says what happens.
- Bottom padding clears the dock: dock height + bottom gap + gesture inset + 16.
- Switches, segmented choices and swatches change settings in place. A row only opens a new screen when its setting needs more than one control.

## Dock

One floating glass pill with the four tabs, and a separate glass circle for Send clipboard beside it on the thumb side.

| Part | Value |
| --- | --- |
| Pill | 52 dp tall, fully rounded, 16 dp above the gesture inset. Center the entire group at up to 304 dp wide with 16 dp minimum side margins where space permits |
| Clipboard button | 52 dp circle, 8 dp right of the pill, upward-arrow clipboard icon in accent |
| Tabs | Home, Folders, Devices, Settings. Icons only, 24 dp, each with an accessible name and selected state |
| Selected tab | Solid icon in ink. No capsule, dot or label. Folder and device details keep their parent tab selected. Tapping it returns to the list |
| Other tabs | Outline icon, 1.6 stroke, one step quieter than muted: #5F6B77 light, #9AA2AB dark. Light: 5.3:1 on the glass over the page, 3.7:1 worst case over black content (meets the 3:1 icon rule). High contrast uses muted |
| Glass body | The content behind, blurred 6 dp, under a near-solid tint: #1C1C1C at 88 % dark, #FAFBFC at 85 % light. Color, motion and faint word shapes show through; sharp letters do not. Blur and tint are provisional until checked on a phone |
| Glass edge | 1 dp hairline lit from above and below: white 22 % top, 3 % sides, 17 % bottom (dark); ink 6 % top, 10 % sides, 16 % bottom (light) |
| Shadow | Outside the shape only. Light: 0 6 20 ink 14 % plus 0 1 3 ink 8 %. Dark: 0 8 24 black 30 % |
| Not allowed | Inner highlight shapes, sheen caps, diagonal rims, dots, extra selection capsules, collapse on scroll |
| Touch | The glass takes every tap on it. A tap on empty glass never reaches the row behind |

Both buttons use the same material. Android 12+ blurs on the GPU (RenderEffect). Android 8–11 draws the content behind at low resolution and scales it up. Content scrolls under the dock, and the last row scrolls clear of it.

Check with `tools/android_ui_tests.sh`. It renders the dock over plain black, over rows and over a color stripe at two scroll offsets. It asserts that the glass pixels change as content moves, that the last row clears the dock and that taps on empty glass stop there. These are software renders, so check the GPU blur on a phone.

## Transfer status

Use the same numbers on Home, folder detail and notifications. Show a percentage only for a known batch with measured progress. While scanning, show entries checked. While waiting for a total, show the current action and use indeterminate progress.

The engine's activity counters accumulate bytes by direction over the lifetime of the process. Recent files are version history. Neither gives the total size of the current transfer. The dashboard's pending checks and the direct engine's pending changes measure work items, which can include deletions.

For a determinate bar, the engine needs to report the current batch, its total bytes and each object's acknowledged offset. Count resumed bytes once, replace offsets on retry and keep simultaneous peers separate. Mark a finished transfer only after the result is confirmed. Omit speed or time remaining when there is no reliable sample.

## Research

The research folder contains local screenshots and a source manifest for twelve publisher-supplied mobile images. Gallery captures are separate from product screenshots. [Local visual references](../artifacts/sync-0.4.6.2/references/)

| Reference | Observation from the screenshots | Syncslop decision |
| --- | --- | --- |
| Linear Mobile | Dark issue lists use tight vertical rhythm and small leading symbols. | Give folders and devices a shared leading icon column and one supporting line. |
| Things 3 | Names lead, counts follow, and section gaps organize a continuous list. | Put real folder names on Overview. Align touch rows to a consistent gutter. |
| Revolut | A key value appears before actions and account rows. | Lead with current sync state. Place recovery actions beside the affected content. |
| Copilot Money | A chart summarizes history while current transactions remain readable underneath. | Show measured queue totals and timestamps. Show the measured file count during a scan. |
| Nothing X | Monochrome surfaces make selected controls visible with a single change of emphasis. | Separate active navigation from neutral controls using ink, accent, and selection semantics. |
| Arc Search | Browser controls and compact settings leave the underlying content prominent. | Use stable bottom navigation and keep advanced settings one level deeper. |
| X (Dec 2026 redesign) | A floating charcoal tab bar (#191919 over black) with a fine hairline edge, blurred content showing through at about 12 %. | Same material. Syncslop keeps it full size, adds the clipboard circle and marks the tab with a solid icon. No collapse, no selection capsule. |

The Flowscope category index, Appshots flow collections, Dribbble mobile search and Mobbin gallery provided comparisons of screen density and placement. Pixlpin and Figma Community returned access blocks. The publisher screenshots supplied the detailed product evidence. [Screenshot sources](../artifacts/sync-0.4.6.2/references/sources.json)
