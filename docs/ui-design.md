# UI design

Proxer's UI is flat and quiet: white sheets on a cool grey ground, one typeface, ink for the main action
and colour only where it says what a thing is or how it is. This file is the reference for anyone adding a page; the tokens
live at the top of `frontend/src/index.css`.

## Principles

1. **Sheets on the ground.** The page is one colour. Cards, tables and the navigation are opaque sheets on
   it, without blur, gradient or shadow. A box inside a sheet is an inset, never a second sheet. Only what
   floats above the page (dialogs, menus, the command palette) has a shadow.
2. **Status is a lamp and a word.** A state is shown as a round dot plus a word in the colour of the state,
   without a tinted pill around it. Never colour a whole card or row by state.
3. **One primary action per view.** Exactly one filled button, in ink (light on dark in the dark
   mode); it sits at the outer right of the
   page header. Everything else is a button with an edge. A dialog is a view of its own.
4. **Little monospace.** The mono face is for code, logs, IP addresses, IDs and keys. Labels, names
   and numbers are in the text face.
5. **Light and dark are equal.** The mode follows the system; the button in the side bar (or `T`)
   switches it and the choice is stored per browser. Switching back to what the system asks for
   forgets the choice.
6. **Motion only when something happens.** It shows what changed and is over in under 200 ms (the bars of a
   meter take 400): the line under the tabs and the marker of the side bar slide to the new entry (`useGlide`), a new page
   fades in (`usePageFade`), dialogs and menus pop in, a `<details>` opens downwards, a pressed button gives way,
   the busy lamp pulses. The state itself changes at once and never waits for the motion. Move with `transform`
   and `opacity` only, never `width` or `top`. `prefers-reduced-motion` turns all of it off.
   **Nothing jumps and nothing waits twice.** A page starts with what it showed last (`useState(() => seen('/api/…'))`,
   `answers.ts`) and asks at the same time; without that it shows `<PageSkeleton>`, not parts that push each other
   down. Never seed the fields of an editor with `seen()`, and keep "Edit" disabled until the fresh answer is there.

7. **A hue says what, a lamp says how.** Each area of the side bar, each kind of machine and each kind of run has
   a hue. It appears on the icon, on the small tile behind it (`<IconTile>`), on the line under the open tab and in the
   memory bar, never on text or a whole row. `components/looks.tsx` is the one place that maps things to icon and
   hue. No emojis: an icon from `icons.tsx`, or a logo.
8. **Logos only with permission.** A logo of another project is shown only when its licence or trademark policy allows
   it, unchanged, with its credit in `LOGOS` (shown under Settings > Logos) and in `NOTICE`. Everything else keeps
   the icon of its category. Proxer carries none for the tiles of the dashboard: each installation fetches those of its own
   services (`logos.py`), somebody can switch that off, and they are shown nowhere else.

## Status language

| State | Lamp | Text token | Used for |
|-------|------|------------|----------|
| ok | solid green | `--ok-ink` | running, succeeded, built, check passed |
| busy | pulsing blue | `--busy-ink` | job running, VM locked, changed |
| warn | solid amber | `--warn-ink` | updates pending, reboot needed, not as specified, skipped |
| drift | solid violet | `--drift-ink` | spec and reality differ |
| bad | solid red | `--crit-ink` | failed, unreachable, security updates |
| off | hollow ring | `--muted` | stopped |
| none | dashed ring | `--muted` | not created yet, no status |

Components: `<Led tone=… />` and `<Badge tone=…>` (lamp and word; without a tone a quiet
mark in a box) in `components/ui.tsx`; the
job-result words use `.status-<word>` classes. Load bars (`<Meter>`) are 6px, round, filled in the
accent and amber above 80%. A disk or storage turns amber at the limit of the space check (85%), and the memory of a VM or a NAS
never does: a cache counts as used there. An empty cell of a table says in grey why it is empty (`NoValue`).

## Changes and diffs

A change looks the same on every page and needs no colour to be read.

- **A setting** is `<FieldName field=… />` and `<FieldDiff field=… from=… to=… />` (`components/FieldDiff.tsx`):
  "Memory 2 → 8 GB", the old value muted, the new one bold. What came to a list has a **+**, what left it a **−**. In a
  sentence use `fieldWord()` and `changeValue()`.
- **The words are in one place**, `src/changes.ts`: a new field that can show up in a plan, a drift report or a check is a
  line in `LABELS` and, with a unit, in `UNIT`. A field that is not there keeps its own name; the name in the files is always
  the tooltip. Values are never rounded: 2047 and 2048 MB must not look the same.
- **Lines of a file** are `<DiffView diff=… legend={['before', 'after']} />`; two texts without a diff are `<TextDiff>`
  (`components/DiffView.tsx`, `src/textDiff.ts`): line number, a column for the sign, a background for the whole line, the changed words
  marked, long equal parts folded. Long lines wrap, the page never scrolls sideways.
- The backend masks secrets before a diff leaves it; the page shows what it gets. A single value that is named like a secret
  reads "hidden".
- What a change costs (replaced, deleted, a reboot) stands beside the change as its own text or badge, never only inside the diff.

## The hub

Modules, apps and images come from the hub ([hub.md](hub.md)). There are **modules** and **apps**, no "sets": the
word stays in files, routes and tools. The word in the UI is always **hub**
(not catalog, store, registry or built-in), in lower case inside a sentence.

| What | How it looks | Component |
|------|--------------|-----------|
| from the hub, unchanged | boxed mark **hub** | `<HubStateBadge state="hub" />` |
| from the hub, changed here | violet lamp **modified** | `<HubStateBadge state="modified" />` |
| written here | hollow ring **own module** / **own image** | `<HubStateBadge state="own" what=… />` |
| a newer version in the hub | amber lamp **update x.y.z** | `<HubUpdateBadge version=… />` |
| a unified diff | the lines with number and sign, see [Changes and diffs](#changes-and-diffs) | `<DiffView diff=… />` |

- Nothing from the hub is written without a preview: `<HubModuleDialog>` (`pages/Hub.tsx`) shows what
  the module changes on a machine, its steps, the commands on guests and the files or the diff, and holds the one primary button
  (Install, Update). An update of a modified module asks *Take the new version* or *Keep mine* in a
  `.hub-choice` fieldset; the button stays disabled until one is picked.
- What a module does is `<EffectList>`, its steps are `<StepTimeline>`, one line of it is `setsUp()`
  (`components/ModuleWork.tsx`). The words come from the backend (`engine/explain.py`). Their text is put on the page through
  `<Words>`, which marks what is set per machine with a dashed line; it is never HTML.
- A removal that is refused shows where the module is used (`<RemoveModuleDialog>`), with links,
  instead of an error alone.
- A page with two views of the same things (Modules: *In the workspace* / *Hub*) uses `.tabs` of
  links, so each view has its own address (`#/modules/~hub`); the update count sits in the Hub tab.
- After a hub action the page says what happened in a `.status-line` with a green lamp.
- Helpers without JSX (`hubOf`, `cmpVersion`, `sourceLabel`, `useHub`) live in `src/hub.ts`; example
  answers of the hub routes for tests are in `pages/hubFixtures.ts`.
- A feature that works through a module puts `<NeedsModule id=…>` (`components/NeedsModule.tsx`) where it is
  used: a `.needs-module` box with an amber lamp, one sentence and **Install from the hub…**, shown only while
  the module is missing. Never assume a module is there.
- The setup step of a new workspace is `<Setup>` (`components/Setup.tsx`), a dialog the shell renders
  once per browser while the workspace has no modules and no images.

## Tokens

Every colour is written once as `light-dark(light, dark)`. Colour (light / dark):

| Token | Light | Dark | Role |
|-------|-------|------|------|
| `--bg` | `#e4eaec` | `#0f161b` | the ground of the page |
| `--panel` | `#fff` | `#182228` | sheets, buttons, inputs, the chosen entry of a segmented control |
| `--panel-2` / `--row-hover` | `#f2f5f6` | `#202c33` | insets, code, hovered things inside a sheet |
| `--pop` | `#fff` | `#1d2930` | dialogs, command palette, menus |
| `--rule` / `--rule-strong` | `#dce3e6` / `#c3ced3` | `#2a373f` / `#40505a` | separators / edges of buttons and boxes |
| `--field-edge` | `#758690` | `#71838e` | edges of inputs (3:1) |
| `--text` / `--muted` | `#14212b` / `#53626d` | `#e9eff2` / `#9faeb7` | text / secondary text |
| `--accent` | `#1b50c8` | `#93b4ff` | links, selection, focus, load bars |
| `--primary` / `--on-primary` | `#14212b` / `#fff` | `#e9eff2` / `#14212b` | the primary button and its text |
| `--led-ok` / `--ok-ink` | `#1c8a62` / `#126647` | `#4fcb9c` | lamp / text |
| `--led-warn` / `--warn-ink` | `#b87200` / `#7d4a00` | `#f2b24b` | lamp / text |
| `--led-crit` / `--crit-ink` | `#d0312d` / `#b3211e` | `#ff7f77` / `#ff9a93` | lamp / text |
| `--led-drift` / `--drift-ink` | `#7b45c4` / `#6a35b0` | `#be95f7` / `#cba9fa` | lamp / text |
| `--console` | = `--panel-2` | = `--panel-2` | code and logs, in the mode of the page |

The lamp colours are for dots, bars and borders (3:1 on every surface); text uses the `-ink` token, which
keeps 4.5:1 on the ground, a sheet and an inset in both modes. Module categories use `--cat-*` (via
`.c-blue` … `.c-coral`).

Type (self-hosted, the CSP allows only 'self'):

- **Instrument Sans** (variable, `@fontsource-variable/instrument-sans`): everything, 14px base, 12.5px smallest
  (12px in the navigation of a phone). A page has one `h1`, its cards are `h2`, parts of a card `h3`. Headings are 600 with slightly tighter letters, the page title is 27px.
- **Red Hat Mono** 400/600 (`src/assets/fonts`): code, logs, IPs, IDs.
- **Barlow Condensed** and **Nunito** (`@fontsource`): only in the themes *Rack* and *Blocks* of the dashboard.
- Scale: 12.5 / 13 / 14 / 16 / 18 / 27 px (`--fs-xs` … `--fs-2xl`).

Shape: 14px for sheets (`--r-3`), 10px for boxes inside a sheet (`--r-box`), 8px for buttons and inputs
(`--r-2`), 6px for small marks (`--r-1`). Buttons and inputs are 36px high (`--control`), 40px at 720px and
below. Tabs are words on a line, the open one underlined. Focus is a 2px accent ring with a 2px gap, on
everything.

## Layout

```
 Proxer                Machines  Rollout  Drift  Updates  Images
 [ Search   Ctrl K ]   -------------------------------------------------------------------
   Overview            Machines   4 machines  3 running    [Add hardware] [New machine]
   Apps                [ All 4 | Virtual machines 3 | Hardware 1 ]  [ Search            ]
 > Machines            +-----------------------------------------------------------------+
   Network             | pve  [ db-01      | gateway |                                  ] |
   Storage and backups | gateway  * running   10.0.0.101   2 CPU, 2 GB   CPU --  RAM - … |
   External services   | db-01    * running   10.0.0.105   4 CPU, 8 GB   CPU -   RAM - … |
   Activity            +-----------------------------------------------------------------+
   Building blocks

 * pve
   Settings
```

- The **side bar** (`components/Navigation.tsx`) holds the search, the areas, and at its foot the Proxmox
  connection (lamp and node), the runs that are going, the settings, the account, the light/dark switch and the
  version (which opens the shortcut overview).
- Every page belongs to one area; `src/nav.ts` is the only place that says which. The pages of the open area are
  **tabs** at the top of each of them (`<AreaTabs>`). An area with one page has no tabs. A page about one single
  thing (a machine, a run, a module) has none either: it starts with a link back to its list. Its area stays
  marked. Add a page by adding a line to its area. Addresses (`#/updates`) do not contain the area, so a link
  never breaks when a page moves.
- On a phone the tabs scroll sideways when they do not fit, and the open one is brought into sight.
- A state that other pages link to is part of the address: `#/runs/failed`, `#/rollout/~drift/<machine>`.
- Pages that belong together are one tab with a switch in the head (`components/Views.tsx`: map and list, rollout and drift and
  deletions, checks and schedules). A page that moves keeps its old address: a line in `MOVED` (`nav.ts`).
- A page an account cannot use has no tab, and an area without a page has no entry (`navFor`).
- Keys: `Ctrl/Cmd+K` or `/` search, `D` the overview, `1`-`9` the areas, `,` settings, `T` light/dark,
  `?` the list of keys. They do nothing while typing in a field or while a dialog is open. A text that names the key
  uses `MOD` (`shortcuts.ts`): the command key on a Mac, Ctrl elsewhere. A click beside a `<Modal>` closes it only
  while nothing was entered in it.
- A flow in steps (new machine) is a row of `.steps`: the number in an ink circle on the open
  step, a green tick on the ones done. `Ctrl/Cmd+Enter` goes on and saves on the last step. The same
  areas of an existing object are plain `.tabs`. Layout: `.wizard` (form card + `.wizard-side` summary),
  `.wizard-foot` for Back/Next. Code previews stay closed until asked for (`B`, "Show blueprint").
- What a thing depends on, in order, is a `.chain` (`<Chain>`, the page of an app): one box per part with its lamp, and
  the line before a broken part is cut. A part nobody looked at has a grey lamp, never a green one. On a phone it stands
  upright.
- What the whole lab depends on is the **map** (`.map`, `pages/LabMap.tsx`; the rules for it are in `src/labmap.ts`). Everything has a
  fixed place, whatever its state, so nothing jumps while it refreshes. Lines have right angles with round corners and run
  only in the gaps between the columns and in the free strip of a sheet, never over a box. What would be on almost every
  machine (DNS, backups) is dotted and drawn when asked for. The selected part has the accent colour, the rest steps back,
  and a broken line is red *and* dashed. Every line is there in words too: that is what a phone and a screen reader get.
- A choice between things that exist is a `.choices` list: radio buttons, the suggestion first, what speaks against one
  under it. More than five are shortened.
- The **dashboard** of the services (`ServiceDashboard.tsx`, the rules in `src/serviceDashboard.ts`) is a board of 12 columns
  (`src/board.ts`) with tiles that are links, widgets and headings, each where somebody put it. On a narrow screen they follow in the
  order they are read. Its looks are in `src/dashboard.css`: a **theme** is a set of tokens on `.sd-canvas[data-look]` and a few rules of
  its own. It sets the tokens of the app anew, so lamps, lists and inks follow, and a theme that is always dark sets `color-scheme`.
  Raw colours belong there and nowhere else. Every theme keeps 4.5:1 for text, and tells what is down without colour alone.
  A new theme = an entry in `models.DASHBOARD_THEMES`, `types.ts`, `THEMES` and a block there. The editor
  (`DashboardEditor.tsx`) works with a pointer, a finger and the keys alike; things that make room slide by `left` and `top`, the one exception
  to "move with `transform`". Its kiosk
  mode (`#/dashboard/kiosk`) is drawn by the shell without side bar, tabs, bars and keys. Its lasting link (`#/kiosk/<key>`) is drawn before the
  login and the shell, and nothing on it leads into Proxer. A tile has the hue of its logo, else of what it is, until somebody
  picks another one of the `--cat-*` hues. A tile that is fine says so with its lamp alone (the word is there for a screen reader and
  under the pointer); one that is not has the word, too.
- Content is centred, at most 1400px wide. Page header = title, a short line of facts beside it
  (`.title-row` + `.page-facts`), the actions on the right with the primary one outermost.
  A fact that filters the list below is a button `.fact.fact-switch` with `aria-pressed`; `.active` while it is set.
- **The content comes first.** What stands above it is one line of facts, one sentence about the page (what it is for, not
  how it works; that belongs in the user guide or in "Good to know") and one row to filter. No tiles with sums, no second row of
  filters: a list of choices is a `<select>` with the number in each entry (`<CatalogFilter>`). A number that is zero,
  and a card or a choice with nothing in it, is left out.
- What is fine is folded with its number (`.card-fold`, "14 checks passed"), what needs somebody stays open.
  For the rows of a list there are `useStateList` (`src/stateList.ts`) and `components/StateList.tsx`: `StateFacts` = the numbers above it
  as switches, `StateRows` = the rows of a table, the fine ones behind one line, `FoldCard` = a folded card. Few rows, and a list in which
  nothing is open, stay unfolded. An error or a warning is never inside a fold.
  A log puts neighbours that say the same on one line that opens (`alike` in `pages/runList.ts`, `components/AlikeRows.tsx`), from three on;
  what failed, runs or waits is never in such a group.
  What only could be tidied ("Move into a job…") is a quiet line with a link, not a box: boxes are for what is wrong.
- Plan, apply, configure and deploy have no buttons of their own in page headers. The Rollout
  page shows the plan and starts the run. The way there is the bar with open changes (`OpenChangesBar`, on top of every
  page, only while something is not rolled out). "Review rollout" stands on a machine's page, only while that machine
  has open changes.
- Three labels keep reading and changing apart: "Check software" (run `check`, changes nothing) and
  "Roll out software" (run `configure`) on a machine or host, from `SoftwareButtons` or the menu of its row, and
  "Review rollout" (a page, starts nothing). Tooltip and accessible name carry the target and the effect.

- **Actions of a row** are in a `<RowMenu>` (three dots) once there are more than two. Each entry has an icon and a
  label; a note below it says what a run does, so no tooltip is needed. An entry that asks first ends with "…". Entries
  that do not apply are left out, not greyed.
- **Several rows at once**: a box in front of the row, "Select all" in the toolbar, and a `.bulk-bar` that is only there
  while something is ticked (`MachineBulk.tsx`). An action counts only rows in sight, asks first, and names what it leaves
  out and why. Each action is one run or one commit, never a loop of requests.
- Machines, containers and hardware share **one list** (`VmList.tsx`). What a row shows comes from `MachineItem`
  (`machineItems.ts`); a new kind of machine is a function that makes one.
- The bar of a node (`.mem-bar`) shows parts of a whole by width, all of one kind (memory in use now): tinted = a machine,
  hatched = everything else, empty = free. A maximum is not a part and stays in the text. The names in it are
  a help only, the numbers are in the text above it and in its accessible name.

- **Settings of a connection and its contents are two places.** The connection (address, credentials) is under
  External services (`#/integrations`). What it holds is where one looks for it: DNS records and proxy hosts in the network area,
  datasets and shares on the page Storage (`ConnectionPage.tsx`: one section per connection, with its state, Check and
  Apply), a backup server on the page Backups. Each links to the other.
- **Pages that edit `proxer.yaml`** (Settings, Notifications) share `useSettingsDraft()` and the button `<SettingsSave>`. A save
  puts the changed fields on top of what is stored then, so two pages do not overwrite each other. `useSection()` scrolls
  to the card an address names (`#/settings/runs`, `#/users/tokens`): link to the card, not only to the page.
- A long list of blocks (Variables by machine) starts closed, with the numbers that matter in each header, and a filter
  opens what it finds. The switch is a button of its own with `aria-expanded`, never the whole header.
- A list beside its content (`.code-split`) folds above it on a narrow screen, closed.
- The bar of a subnet (`.amap`) shows places on a line: tinted = Proxer assigns from here, hatched = DHCP, marks = used
  addresses. Everything in it is in the table below as well.

- The **overview** (`Dashboard.tsx`) speaks first: its heading is a sentence made from what needs a person (`headline()`).
  It claims nothing before the machines, the hardware and the runs have answered, and it never says that all is well
  while a part could not be loaded. Every item says what its link does (`action`). No tiles with bare numbers.
- A table column that would be empty in every row is left out.

- An empty cell stays empty, without a dash: `.table.fold` leaves it out on a phone, where a dash without its column head
  says nothing. For the same reason a value there carries its own word ("3 backups", "at most 500 GiB").

## Narrow screens

The UI is checked at three widths: 390px (phone), 768px (tablet) and 1280px (desktop). The page itself
never scrolls sideways; a wide table scrolls inside its `.table-wrap`.

- **900px and below:** the side bar gives way to a line on top (connection, search) and a bar at the bottom with
  four areas and **More**. More opens the side bar as a menu with all areas, the settings and the account. It
  closes on Escape, on a click outside and when the page changes.
- Between 900px and 1400px the side bar takes 224px of the width: a breakpoint for page content has to count it in.
- **A table whose columns do not fit gets a compact list** for these widths instead of a minimum
  width. For a plain table that is the class `.table.fold` without a `.table-wrap`: its cells wrap, and on a phone each
  row stacks them with the menu (`td.fold-menu`) at the top right; long names carry `.token`. For richer rows the
  Machines page is the pattern: a row (`.mrow`) is a grid with named areas, and a breakpoint only
  places the same cells anew, so nothing is built twice or hidden.
- Controls stay links and buttons in reading order, so the keyboard reaches them without extra work.

Manual check after a change to the navigation or a list page, in light and dark:

1. At 390px open Machines with a long name (40+ characters) in the list. Nothing is cut
   off, `document.documentElement.scrollWidth` equals `window.innerWidth`.
2. Tab through the list: name, modules, backup, the three dots, in that order for each row. Enter on the dots opens the
   menu with the focus on its first entry, the arrow keys move, Escape closes it and the focus is back on the dots.
3. Open **More**: all areas are there, the open one is marked, Escape closes it and the focus is back on the
   button. The last line of a long page can be scrolled clear of the bottom bar.
4. At 768px the same. At 1280px the side bar is there.

![Overview and machines at 390, 768 and 1280px, light](screenshots/narrow-light.jpg)
![The same in dark](screenshots/narrow-dark.jpg)

## Roles, read-only and unsaved changes

- `useRole()` (`src/me.ts`) gives `canWrite` (operator or admin) and `admin`. Hide write actions
  (save, delete, run, power) when `canWrite` is false; the API refuses them anyway.
- For an action on a machine ask `can(machine)` (right `run`; `can(machine, 'delete')`, `canOn(machines)`): an
  account can be limited to some machines (`limited`). It includes the role.
- A form a viewer can open is wrapped in `<FormArea readOnly>` (a disabled fieldset) and shows
  `<ReadOnlyNote>` ("Read-only: your role is viewer") where the save button would be.
- An editor with a save button calls `useDirtyGuard(dirty)` (`src/router.ts`): it asks before
  the route changes or the tab closes. Call the function it returns right before a navigation
  the form starts itself after saving.
- A session that ends while the app is open never navigates away: `<SessionExpired>`
  (`components/SessionExpired.tsx`) puts the login card on top of the page, which stays mounted and
  `inert`. The API client (`src/api.ts`) holds GET requests until the login and sends them again;
  any other call fails with "session expired" and the user repeats it. Pages need no code for this,
  but must keep showing API errors through `<ErrorBox>` so a refused save is visible afterwards.
- A button that starts a run says "Starting…" from the last confirmation until the answer, in the same width
  (`.swap-label` with the other label in `data-other`), takes no second press and keeps the keyboard focus
  (`aria-disabled`, not `disabled`). A failed start is shown next to the button. No invented progress.
- Still placeholders (`.skel`, `aria-hidden`) stand in for a form on its first load only, with a visible
  "Loading…" beside the title. A failed load shows the error instead; a later reload never covers content.
- Errors go through `<ErrorBox>` / `<ErrorText>`: a "[run <id>]" marker in the message (the API
  client adds it to "another job is still running") becomes a link to that run.
- The state of a machine or an app comes from `useStates()` (`src/states.ts`, `GET /api/states`): `<StateLine s={…} />` shows it,
  `<NextStep s={…} />` is the one button for it. No page works out a state of its own.
- A run that waits in the queue has the hollow lamp and the word **waiting** (`stateWord()` in `jobUtils.ts`), says what
  it waits for, shows no duration, and its button is **Take back**.
- Words: a **job** is a job definition, a **run** is one execution; see the glossary in
  [user-guide.md](user-guide.md#glossary).

## Questions and "Saved"

One question for everything that goes or cannot be taken back: `ask(text, { action, danger, usedBy, typed, title })`
(`components/Confirm.tsx`). It resolves to the answer; `<ConfirmHost>` in the shell shows it as a dialog whose heading is
the first sentence of `text` and whose button carries the verb of the button that opened it. No `window.confirm`
for these (the questions about leaving unsaved input stay the browser's: only it can hold a page).
A question is answered, not clicked away: a click beside it does nothing, Escape and Cancel say no, and so does
leaving the page. The focus starts on Cancel when something is lost and on the action otherwise. A text that does not
start with its question gets a `title`.

- A change to a **draft** asks nothing: it is not saved yet, and the page says "unsaved".
- What **deletes in the workspace** or changes something outside Proxer asks, red (`danger`), and names what still
  uses the thing (`usedBy`, or the lines of `usageQuestion()`).
- What **loses data on Proxmox** (destroy, replace) has the name typed (`typed`: the machine, or "3 machines").
- What is saved the moment it is chosen (a role, a switch) says so with `saved()` (`components/Saved.tsx`); a form
  with a save button says it on the button.

## Texts and the documentation

The UI says what is there and what happens. Why it is so and how it works is in the
[documentation](https://bernotese.github.io/proxer-docs/).

- The head of a page has one short sentence at most, the hint of a field one short line. No paragraph explains a
  mechanism.
- **What stays in the UI**, however short: a prerequisite that is missing and what to do about it, a loss of data, a
  downtime or a replace, what a right or a switch means for security, an error with its next step, the state of
  something, and the next action of an empty state. The place where somebody decides says the consequence itself; a
  link does not replace it.
- Background gets a `<DocsLink to="…" />` (`components/DocsLink.tsx`): "Docs", in a new tab, with a name for screen
  readers. At most one in the head of a page and one in a card (or a section of it). Never in the hint of a `<Field>`: that is inside its
  label.
- The pages it leads to are in `src/docTargets.json`, one line each, and nowhere else. The backend's links
  (`doc` in `needs.py`, `updatecheck.py`) start with `config.DOCS_SITE`, the same address.
- Before a text goes from the UI, its content has to be on the page of the documentation. `npm run docs:check` (in
  `frontend/`) says whether every page and heading exists. It asks the published site, or a local build with
  `npm run docs:check -- <proxer-docs>/dist`. CI does not run it, because the documentation is a repository of its own.

## Building a page

Reuse the shared classes: `page-head`, `card` (or `<Card>`), `stack`, `split`, `grid`, `table`
(wrap wide tables in `.table-wrap`), `tabs`/`tab`, `segmented`, `field`/`<Field>`, `chip`,
`badge`/`<Badge>`, `<Led>`, `<RowMenu>` for the actions of a row, `<Empty>` for empty states, `<Modal>` for dialogs (focus, Escape, focus
trap; a dialog that is not a `<Modal>` uses `useDialogFocus()` for the same), `<ListInput>` for list fields (keeps trailing commas and new lines while typing), `button.primary` for the one main action of
a view (`<RunButtons quiet>` where a save button is that action), `button.danger` for removals. Put page CSS in its own section at the end of `index.css` and
use tokens, never raw colours.

**Say what a function needs.** A function that rests on another part (a connection, a module, a backup server) gets an entry
in `backend/proxer/needs.py` and a row in the table of the user guide; a test compares them. Its page shows
`<GoodToKnow ids={[…]} />` below the header. With `warn` it also shows a line without a click when the function is in use and
something from another page is missing. A dialog that cannot succeed says so before its button is pressed
(`<NoBackupPlace>`), not only in the log of the run.
