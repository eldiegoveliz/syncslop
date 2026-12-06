# Syncslop 0.4.6.2

Open the app to answer three questions. Is sync healthy? Which folder or device needs me? What can I do about it?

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

The Flowscope category index, Appshots flow collections, Dribbble mobile search and Mobbin gallery provided comparisons of screen density and placement. Pixlpin and Figma Community returned access blocks. The publisher screenshots supplied the detailed product evidence. [Screenshot sources](../artifacts/sync-0.4.6.2/references/sources.json)

## Color and typography

Keep the original two white circles on blue (#2862B5). Each theme has one selected interaction color plus three neutral shades. Light uses #FAFBFC, #18202A and #52606D. Dark uses #000000, #EDF0F3 and #ABB4BD. Status uses words and simple symbols. The accent can be blue, plum or copper. Higher text contrast makes secondary copy the same ink as primary copy.

Use the system sans serif in Regular and Bold. The four sizes are 14, 16, 22 and 26 sp on Android, with equivalent CSS sizes on desktop. Larger small text raises the 14 size to 16 and keeps headings stable. Android also honors system font scaling. Both reading options are independent and persistent.

## Layout and interaction

Use 20 dp phone gutters, 16 to 24 dp section gaps and touch targets of at least 48 dp. Whitespace and bold headings group related rows. Use visible input boundaries and keyboard focus indicators. Show secondary text for measured status, timestamps or instructions.

Overview starts with sync status and freshness, followed by real folders and devices. Each row opens detail. Navigation stays in thumb reach on phones and in a rail on desktop. The mobile dock uses icons with accessible names and a house for Home. A neutral capsule marks the selected dock icon. File activity separates direct payload measurements from relay queue-to-receipt timings. Page changes and selection feedback are immediate. Preserve focus and unsaved values during background refreshes.
