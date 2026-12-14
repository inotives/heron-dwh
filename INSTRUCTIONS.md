# Instructions

Maintenance procedures for this repository.

## Update the Trinary skills

The `trinary-agents`, `trinary-rapid`, and `trinary-tweak` skills come from the
[`inotives/trinary-agents`](https://github.com/inotives/trinary-agents)
repository. This repository installs them from a local clone at
`../trinary-agents` (`skills-lock.json` records `"sourceType": "local"`).

Layout:

- `.agents/skills/<skill>/` holds the skill files.
- `.claude/skills/<skill>` is a symlink to `../../.agents/skills/<skill>`.

Keep this layout. `npx skills add` replaces the symlinks with copies, so step 4
moves the files back.

### Steps

1. Update the source clone and check the versions.

   ```sh
   git -C ../trinary-agents switch main
   git -C ../trinary-agents pull --ff-only
   for s in trinary-agents trinary-rapid trinary-tweak; do
     echo "$s: $(cat .agents/skills/$s/VERSION) -> $(cat ../trinary-agents/skills/$s/VERSION)"
   done
   ```

2. Create a branch. Never update on `main`.

   ```sh
   git switch -c chore/update-trinary-skills
   ```

3. Install the skills from the local clone.

   ```sh
   npx -y skills add ../trinary-agents \
     -s trinary-agents -s trinary-rapid -s trinary-tweak \
     -a claude-code -p -y --no-telemetry --no-gitignore
   ```

   This updates `skills-lock.json` and writes copies to `.claude/skills/`.

4. Move the files into `.agents/skills/` and restore the symlinks.

   ```sh
   for s in trinary-agents trinary-rapid trinary-tweak; do
     rm -rf ".agents/skills/$s"
     mv ".claude/skills/$s" ".agents/skills/$s"
   done
   git checkout -- .claude/skills
   ```

5. Verify that each skill matches the source and each symlink is intact.

   ```sh
   for s in trinary-agents trinary-rapid trinary-tweak; do
     diff -rq "../trinary-agents/skills/$s" ".agents/skills/$s" && echo "$s matches"
   done
   ls -la .claude/skills
   ```

   Expected: three `matches` lines and three symlinks. `git status` shows
   changes only under `.agents/skills/` and in `skills-lock.json`.

6. Read each new `CHANGELOG.md` section.
   - If the workflow changed, update the skills table in `AGENTS.md`
     (**Trinary workflows**) to match.
   - If a release has a **Migration** section, check open records in
     `trinary-workspace/` against it. Finish or restart incompatible work as
     the changelog directs.
   - Search for references to removed files:
     `git grep -nE '<removed file names>' -- . ':!.agents'`.

7. Run the secret scan, commit, and open a pull request.

   ```sh
   docker run --rm -v "$PWD:/repo" ghcr.io/gitleaks/gitleaks:v8.28.0 git /repo --redact --no-banner
   ```

   Name the old and new version of each skill in the commit message and pull
   request description.
