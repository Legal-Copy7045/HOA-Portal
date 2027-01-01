# Security review: release 0.241.0

The checks of a release run on the owner's PC instead of GitHub's machines, and start sooner (D-CI-BRUCE): the workflows, `.github/scripts`, the tests' kept database, and two small fixes in the install scripts. Nothing on the portal's pages, no migration, no dependency changed.

Three fresh read-only reviewers read the change on 2027-01-01 (UTC): bugs, claims and exposure. **Counts:** critical 0, high 2, medium 3, low 17, info 8 (the same finding from two reviewers counted once). The high one could have weakened a check, never the portal.

## Fixed

- **A shared folder on the PC (high):** two small jobs fetched only part of the code into the folder the PC's jobs share. Git then leaves old file contents out of every later fetch there, and the secret scan would have failed or missed them. They fetch everything now; a test keeps it so.
- **A waiting job that holds its own runner (medium):** the recheck after a review comment leaves a result that has not started alone, and waits five minutes at most.
- **Only the base's scripts decide (low):** the job that decides where a pull request runs no longer runs a script of the pull request. A Dependabot pull request's recheck stays on GitHub.
- **The kept test database (low):** a statement that fills a list a migration uses counts as part of it.
- **The secret scan (low, older):** neither a comment on the line nor an ignore file can allow a leak; only main's list does.
- **The weekly artifact (low):** the PC's folder names, which hold its user's name, are left out.
- **Smaller:** the privacy guard reads commits on manual runs again, a browser container left by a killed job is removed by a later run, and the guides say how long the nightly report is kept.

## The fixes of the night

Three more reviews read what was fixed after the first: the household rule for sign-in resets, the install with a key, and the made-up community in January. All of it was found before the release.

- **The folder of the update key (high):** the hardening script would have closed it to the user who fetches the updates, so updates would have stopped on that server. Both scripts keep it open to read; the key itself stays readable by its owner alone.
- **Installing with a key (two medium):** git runs as the owner of the clone, and a clone made in the portal's own folder stays on the branch the updates need.
- **Sign-in resets in one's own household (found by the full check, medium):** refused for starting and approving, offered on no page, and a household member doesn't count as somebody who can reset for the emergency commands.
- **Smaller (low):** the closing note names only the key file to delete; a clone that can't be read says so.

## Accepted

- GitHub's own checkout step, as a pull request of the owner's pins it, runs on the PC before the answer is known. Compiled Python files, downloaded packages and the browser image are shared between runs there. Two jobs that may write to GitHub run there. All of it needs someone who can push a branch, today the owner alone.
- An install from a clone without a key still uses what is checked out (CLM-048; older than this release): the guides install with a key.

## Checked

No fork, Dependabot or outside comment gets code to run on the PC through these workflows. While the repository is public, GitHub's setting "Require approval for all external contributors" stays necessary. Releases, tags and the private terms stay on GitHub. bandit, zizmor and shellcheck report nothing. Not tried on the PC before the merge: a pull request that changes workflows runs on GitHub's machines.
