# Style guide for the superlite cloud docs site

Goal: pages that teach. A reader leaves with a mental model, has seen an example, and knows what to type. A TL;DR sits at the top for the reader in a hurry. Understanding is the goal, not brevity.

Site: https://iha2.github.io/superlite-cloud/. Every internal link starts with the base path `/superlite-cloud/`.

## Page shape (every page except `index.mdx`)

1. Frontmatter: `title`, `description` (one sentence), `sidebar.order`.
2. **TL;DR first**: a Starlight aside of at most 60 words (1 to 3 short sentences or bullets). In `.mdx`, `import` lines may come before it.

   ```md
   :::tip[TL;DR]
   A run is one task on its own branch. You submit it, approve the plan, and fetch the branch when it is done.
   :::
   ```

3. **A diagram before the first `##` heading**: mermaid, or a ```` ```text ```` block for a transcript or ASCII picture.
4. Sections that teach. Suggested: `## How it works` (mental model and why), `## Example` or `## Example: <scenario>` (required on guide pages: a realistic walkthrough), `## Good to know` (edge cases, what is never done), `## Next`.
5. At most 900 prose words (text outside code fences and tables). Aim for 300 to 600.

`index.mdx` is the splash page and is exempt from the TL;DR, the diagram and the word cap.

Guide pages are the groups `start`, `use`, `run` and `server`. Reference pages (`reference`) need the TL;DR and can lead with tables, but add a diagram or a short example where it helps.

What the checker enforces (`docs-site/checks/check_pages.py`; problems start with the page path, for example `run/lifecycle.mdx: ...`):

- the first non-blank body line (lines starting `import ` skipped) is exactly `:::tip[TL;DR]`, closed by a `:::` line, with at most 60 words inside;
- on guide pages, a ```` ```mermaid ```` or ```` ```text ```` block before the first `## ` heading, and a heading starting `## Example`;
- every mermaid block starts with `flowchart`, `sequenceDiagram`, `stateDiagram-v2` or `gitGraph`;
- at most 900 prose words;
- every `slcloud <command>` in code exists in `src/slcloud/cli.py`; every `SLCLOUD_*` name exists in `src/slcloud/`, `compose.yaml` or `.env.example`; every `/api/...` path exists in `api.py`; the first column of `reference/mcp.mdx` holds real tool names from `mcp_server.py`; `/superlite:<x>` is one of `runs`, `watch`, `attach`, `detach`, `give`; `superlite-cli <x>` is `cloud`;
- no real token: `slc_` followed by 20 or more word characters is flagged, so write `slc_…`;
- every screen is one of `slcloud-init`, `cloud-login`, `submit-task`, `runs-list`, `watch-pane`, `attach-nudge`, `give-run`, `run-branch`, `signin-page`, and its italic caption line follows the image;
- every link starts with `/superlite-cloud/` and resolves to a page.

## Teaching rules

- **Mental model first.** Say what the thing is in plain words, with an analogy when it helps: the repo cache is "a bare copy of your repository the server keeps, so each run clones from it fast".
- **Not repetitive.** Each concept has one home page where it is explained in full. Elsewhere, link to it with one clause.
  - Homes: what superlite cloud is in `start/introduction`; installing in `start/install`; first run in `start/quickstart`; the map of concepts in `start/concepts`; signing in and tokens in `use/login`; submitting and asking in `use/asking`; the commands you type in `use/commands`; who owns a run and giving it away in `use/ownership`; the run lifecycle in `run/lifecycle`; the repo cache in `run/repo-cache`; branch and run names in `run/names`; the sandbox and keys in `run/sandbox-and-keys`; live events in `run/live-events`; server commands in `server/commands`; settings in `server/configuration`; Podman in `server/podman`; backup and restore in `server/backup`; HTTPS in `server/https`; server security in `server/security`; the CLI table in `reference/cli`; MCP tools in `reference/mcp`; REST routes in `reference/rest`.
  - `start/concepts` is the map: one or two lines per concept, one overall diagram, a link to each home. It maps; it does not explain.
- **Examples everywhere.** Every guide page has at least one walkthrough: what you type, what you see, what you answer, what happens. Show it as a ```` ```text ```` transcript:

  ```text
  you        slcloud init
  slcloud    prints the first admin token, once
  you        slcloud token create
  ```

  Lines the program prints must match what the code prints; read the source. Where the exact wording is not in the code, keep the line plainly descriptive instead of inventing output.
- **Screens.** A screen is a PNG: `![alt](../../../assets/screens/<name>.png)` followed by an italic caption line. Only the nine names above exist. Show a screen where it saves words; do not add one for decoration.
- **Illustrations.** Use Starlight components where they make things visible (the page must be `.mdx`; import only what you use from `@astrojs/starlight/components`).
  - `<FileTree>` for folders: the data folder, the repo cache, a run's work folder.
  - `<Steps>` for ordered things the reader does.
  - `<Tabs>` for Docker vs Podman, or one agent vs another.
  - Asides (`:::note`, `:::caution`, `:::tip[...]`) for promises ("the server never sees your key in clear") and gotchas.
- **Translate internal tokens.** When the reader must react to a printed line, quote it once inside an example and say in plain words what it asks and what each answer does. Do not build prose out of tokens.
- **Secrets.** Never write a real token or key. Tokens are `slc_…`. Keys are named by their setting, for example `SLCLOUD_MASTER_KEY`, never by a value.
- Facts only from this repo (`README.md`, `SECURITY.md`, `compose.yaml`, `Dockerfile*`, `src/slcloud/`, `docs/plans/`) and the page's `docs-site/research/facts-*.md`. When they disagree, the code wins over the README. A fact not there is not written.

## Diagram rules

- Allowed mermaid types: `flowchart`, `sequenceDiagram`, `stateDiagram-v2`, `gitGraph`. No gantt, class, pie or `graph`.
  - `gitGraph` for branches (your branch and the run branch).
  - `stateDiagram-v2` for the run lifecycle.
  - `sequenceDiagram` for who talks to whom (You, the CLI, the server, the worker, git).
  - `flowchart LR` for a pipeline left to right; `flowchart TD` for a hierarchy or decision.
- About 12 nodes at most, short labels (verb first for steps, noun for things). Quote any label with punctuation: `A["/superlite:runs"]`.
- Show the human as a distinct node (`You`) and mark every point where the human decides (approve the plan, answer a question, fetch the branch).
- Draw the real branch, folder and setting names.
- A diagram must make sense on its own. The text adds what the picture cannot (why, when) and does not repeat it. Every node carries meaning; no decoration.
- Use a `text` block for ASCII art only when it is a transcript or a picture that mermaid cannot draw.

## Voice

- Second person ("you submit", "you approve"). Present tense, active voice: "the worker clones the repo", not "the repo will be cloned".
- Short sentences, one fact each.
- No "simply", "just", "easily" or "obviously".
- Gloss a term in one line the first time it appears, then link to its home page.
- Use the same word for the same thing on every page (always "run", always "worker").
- Commands, settings and file names in backticks, exactly as in the code. Links are site-absolute: `/superlite-cloud/<group>/<page>/`.
- Titles name exactly what the page shows ("Back up and restore", not "Overview").
- Use tables for lookups, lists for 3 or more parallel items, prose for the rest. Keep a table cell to one sentence.

## Do and don't

- Do put the command a reader types in a code block; do not describe it in a sentence only.
- Do say what is never done where it builds trust.
- Do show real output or a real result in the example; do not invent output.
- Do not explain internals twice; link to the page that owns the concept.

## Page homes

- `index.mdx` (splash, exempt from the TL;DR)
- `start/`: `introduction`, `install`, `quickstart`, `concepts`
- `use/`: `login`, `asking`, `commands`, `ownership`
- `run/`: `lifecycle`, `repo-cache`, `names`, `sandbox-and-keys`, `live-events`
- `server/`: `commands`, `configuration`, `podman`, `backup`, `https`, `security`
- `reference/`: `cli`, `mcp`, `rest`

## Sources

- Shape and voice adapted from the style guide of the superlite docs site (`.superlite/ref/superlite-site/research/style-guide.md`), which cites Diataxis, https://diataxis.fr/, and the Starlight getting-started page, https://starlight.astro.build/getting-started/.
- Names, commands and routes: this repo's `src/slcloud/` and `compose.yaml`.
