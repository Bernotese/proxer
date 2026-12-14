# UI design: "Rack & label"

Proxer's UI borrows from the hardware it manages: a server rack with labelled units and status
lamps. The machines page is literally a rack, every other page is a quiet panel around it. This file
is the reference for anyone adding a page; the tokens live at the top of
`frontend/src/index.css`.

## Principles

1. **One bold element.** The rack on the machines page (dark frame, rails with cage-nut holes, one
   unit per machine, a label-tape name) is the signature. Everything else stays flat and calm.
2. **Status is a lamp, not a colour wash.** A state is shown as a small LED plus a word. Never
   colour a whole card or row by state.
3. **Yellow means "Proxer" and "do it".** Label-tape yellow is the brand mark, the primary button
   and the marker of the current page. It is never a status.
4. **Infra density.** 14px base, compact rows, numbers in tabular figures, machine values (IPs,
   IDs, paths, YAML) in the mono face. Labels stay in the sans face, sentence case, never all caps.
5. **Light and dark are equal.** "Daylight" (cool rack steel) and "Lights out" (dark rack). The
   mode follows the OS; the sidebar button cycles system → light → dark (stored per browser).
6. **Motion only when something happens.** The busy LED pulses; dialogs pop in briefly. Nothing
   else moves. `prefers-reduced-motion` turns all of it off (busy becomes a static ring).

## Status language

| State | LED | Text token | Used for |
|-------|-----|------------|----------|
| ok | solid green | `--ok-ink` | running, succeeded, built, check passed |
| busy | pulsing blue | `--busy-ink` | job running, VM locked, changed |
| warn | solid amber | `--warn-ink` | updates pending, reboot needed, not as specified, skipped |
| drift | solid magenta | `--drift-ink` | spec and reality differ |
| bad | solid red | `--bad-ink` | failed, unreachable, security updates |
| off | hollow ring | `--ink-2` | stopped |
| none | dashed ring | `--ink-2` | not created yet, no status |

Components: `<Led tone=… />` and `<Badge tone=…>` in `components/ui.tsx`; the job-result words use
`.status-<word>` classes.

## Tokens

Colour (light / dark):

| Token | Light | Dark | Role |
|-------|-------|------|------|
| `--steel` | `#dce1e5` | `#0f1418` | page background |
| `--bezel` | `#f5f7f8` | `#171e24` | panels, cards, rack units |
| `--bezel-2` | `#e9edf0` | `#1f2830` | inset areas, hover |
| `--rule` | `#c4cbd2` | `#2a343d` | hairlines |
| `--ink` / `--ink-2` | `#121c26` / `#4d5b68` | `#e1e7ea` / `#9aa7b2` | text / secondary text |
| `--tape` | `#f5c400` | `#f5c400` | brand, primary action, current page |
| `--patch` | `#1c5bc9` | `#74a9ff` | links, focus ring, selection |
| `--rack` | `#2a333b` | `#070a0c` | rack frame |
| `--console` | `#0f151a` | `#0a0f12` | job logs (dark in both modes, like a serial console) |

All text tokens meet WCAG AA (4.5:1) on `--bezel` and `--steel` in both modes. Module categories use
`--cat-*` (via `.c-blue` … `.c-coral`), tuned per mode.

Type (self-hosted in `src/assets/fonts`, OFL, latin subset):

- **Barlow** 400/500/600/700: UI text. Its roots in road signage keep small sizes legible.
- **Barlow Semi Condensed** 600/700: headings, the brand tape, unit labels, big numbers.
- **Red Hat Mono** 400/600: values only (IPs, VM IDs, paths, code, logs).
- Scale: 11.5 / 12.5 / 14 / 16 / 20 / 28 px (`--fs-xs` … `--fs-2xl`).

Shape: radii 2 / 4 / 6 px (`--r-1` tape and chips, `--r-2` controls, `--r-3` panels). Panels get a
1px border and a machined top-edge highlight (`--edge`), no soft drop shadows. Only floating things
(dialogs, palette, drawer) cast a shadow (`--shadow-pop`).

## Layout

```
+----------+---------------------------------------------------------+
| PROXER   |  Machines        [Review & roll out][Check drift][+ New] |
| [Go to…] |  ● 4 running  ○ 1 stopped  ● 2 with drift              |
|          |  +-rack----------------------------------------------+  |
| Infra-   |  |▪ ● [gateway] running   2 vCPU 2 GB   10.0.0.101 ▪|  |
| structure|  |▪ ● [db-01]   running   4 vCPU 8 GB   10.0.0.105 ▪|  |
| Automat. |  |▪ ○ [builder] stopped   8 vCPU 16 GB             ▪|  |
| Config.  |  +---------------------------------------------------+  |
| System   |  Drift (table)                                         |
| ● token  |                                                         |
+----------+---------------------------------------------------------+
```

- Sidebar (236px) with four groups: Infrastructure, Automation, Configuration, System. Add a page by
  adding one line to `NAV` in `App.tsx`.
- Below 860px the sidebar becomes a drawer behind a top bar; rack units stack.
- `Ctrl/Cmd+K` or `/` opens the command palette (pages, machines, images, modules).
- Content is left aligned, page header = condensed title + one sentence on what the page is.
- Plan, apply, configure and deploy have no buttons of their own in page headers: "Review & roll
  out" opens the Rollout page, which shows the plan and starts the run.

## Roles, read-only and unsaved changes

- `useRole()` (`src/me.ts`) gives `canWrite` (operator or admin) and `admin`. Hide write actions
  (save, delete, run, power) when `canWrite` is false; the API refuses them anyway.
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
- Errors go through `<ErrorBox>` / `<ErrorText>`: a "[run <id>]" marker in the message (the API
  client adds it to "another job is still running") becomes a link to that run.
- Words: a **job** is a job definition, a **run** is one execution; see the glossary in
  [user-guide.md](user-guide.md#glossary).

## Building a page

Reuse the shared classes: `page-head`, `card` (or `<Card>`), `stack`, `split`, `grid`, `table`
(wrap wide tables in `.table-wrap`), `tabs`/`tab`, `segmented`, `field`/`<Field>`, `chip`,
`badge`/`<Badge>`, `<Led>`, `<Empty>` for empty states, `<Modal>` for dialogs (focus, Escape, focus
trap), `<ListInput>` for list fields (keeps trailing commas and new lines while typing), `button.primary` for the one main action of
a view, `button.danger` for removals. Put page CSS in its own section at the end of `index.css` and
use tokens, never raw colours.
