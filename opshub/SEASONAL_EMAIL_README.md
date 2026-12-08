# Seasonal Email tab for OpsHub

Adds a **Seasonal Email** tab next to HER Revocation. Same access as HER Revocation (admin + PS).

## What PS does on the tab

1. Ticket (e.g. EEOPS-70), environment (NA2 / NA / CA / EU), pilot ID, season, send date and time in IST.
2. User list: all enabled users from Starburst (`user_meta_data`, `user_status = 'ENABLED'`), or upload a list (one UUID per line). Starburst goes through HER Revocation's `starburst_ids.py`, with the same optional personal login (used once, never saved).
3. **Check Details** shows the user count, epoch, folder, script name and Jenkins job.
4. **Create PR** creates a branch from `master` (`opshub/seasonal-<date>-<pilot>_<season>-<id>`) with `prod-one-time-scripts/<today in IST, YYYYMMDD>/<pilotId>_<season>.sh` and `<pilotId>_<season>.csv` (e.g. `10106_winter.sh`), and a PR from it to `master` (`_2`, `_3` if that name is already used that day).
5. **Validation** runs on the PR's files as soon as it's raised (see below), shows on the run, and is posted as a PR comment. It runs again whenever the PR changes.
6. **Merge to master** is only possible when validation passed on the PR as it is now (OpsHub merges with the validated commit, so anything pushed after the check is refused). With `SEASONAL_AUTO_MERGE=1` OpsHub merges by itself as soon as validation passes.
7. **Trigger Jenkins** first validates the files again on `master` (what Jenkins will run) and refuses if that fails. It runs `run-script-<env>-ps` with FOLDER, SCRIPT, IP (live `devtoolservices-od` server) and JIRA_REQUEST_ID = SREINFRA-1234 (API_TOKEN uses the job's saved value).
   With `SEASONAL_AUTO_TRIGGER=1` this happens right after the merge.
8. The run shows PR → Validated → Merged → Triggered → Running → Scheduled, with the Jenkins console.
9. **Audit** on each run shows who created, merged and triggered it, the DevTools IP, Jenkins build and result, with timestamps.
10. Finished runs (Scheduled or Failed) are added to OpsHub's **Run History** tab as type "Seasonal Email".

### What validation checks

Any ✕ blocks merge and trigger; ! is a warning only.

| Check | Fails when |
|---|---|
| Files in the PR | The PR has anything other than this run's script + CSV(s) in `prod-one-time-scripts/<date>/`, or deletes a file |
| Script unchanged | The script differs from what OpsHub generated (hand edits: create a new run instead) |
| Environment / Runs as / DevTools command | `ENV`, `USER`, `TOOL` don't match the run's environment |
| Send time | `-scheduledTime` isn't the run's epoch, or the time is less than 30 minutes away / passed (! if > 90 days away) |
| Event type / Subscription check / Email processor | `-eventType`, `-skipUserSubscriptionsCheck`, `-emailProcessorName` don't match the run |
| User files in script | Each CSV isn't used exactly once with `-filePath "$DIR/<csv>"` |
| Script syntax | `sh -n` fails |
| User list format / duplicates / count / rows per file | Non-UUID line (incl. a header), blank lines, repeated UUIDs, row total ≠ the run's user count, > 1,000,000 rows in a file |
| Users belong to the pilot | Any of 200 random users isn't a user of that pilot in that environment in Starburst (! if some are no longer ENABLED; ! if Starburst can't be reached for a Starburst-built list, ✕ for an uploaded list) |
| User count still current | ! if Starburst now returns a different count |
| Other runs for this pilot | ! if another active run for the same pilot, season and environment is within 14 days |
| Ticket | Ticket doesn't exist (! if closed or doesn't mention the pilot) |
| PR target / No merge conflicts | PR doesn't target `master`, or GitHub reports conflicts |

Without a GitHub / Jenkins / Jira token, that step is manual instead (download the folder and raise the PR; copy the five Jenkins values; no ticket comments). Adding the token later makes it automatic.

## Files

| File | Put in `ps-automation/opshub/` |
|---|---|
| `seasonal_email.py` | next to `server.py` |
| `config/seasonal_pilots.json` | `config/` (optional defaults per pilot) |
| `seasonal_install/` (3 files) | `seasonal_install/` |
| `tests/test_seasonal_email.py` | `tests/` |
| `local/mock_jenkins.py` | `local/` (local testing only) |

## Install

```bash
cd ~/ps-automation/opshub
python3 seasonal_install/install_seasonal.py        # patches index.html + server.py, keeps .bak-seasonal backups
python3 -m pytest tests/test_seasonal_email.py -q   # 47 passed
```

Run the installer again after updating the files: it replaces the tab's page and script with the new version.
Undo: `python3 seasonal_install/install_seasonal.py --undo`

## Settings (environment variables)

| Variable | Needed for |
|---|---|
| `SEASONAL_JENKINS_USER`, `SEASONAL_JENKINS_TOKEN` | OpsHub triggering Jenkins |
| `SEASONAL_API_TOKEN_NA2`, `_NA`, `_CA`, `_EU` | optional: each job already has its API_TOKEN saved as the default; set only to override it |
| `SEASONAL_GITHUB_TOKEN` | OpsHub creating the branch, the Utils PR and the validation comments |
| `SEASONAL_GITHUB_MERGE_TOKEN` | optional: the GitHub user allowed to merge to `master` (from SRE). Defaults to `SEASONAL_GITHUB_TOKEN` |
| `SEASONAL_AUTO_MERGE=1` | merge automatically once validation passes |
| `SEASONAL_AUTO_TRIGGER=1` | trigger Jenkins automatically right after the merge (still re-validated on master) |
| `SEASONAL_MERGE_METHOD` | `squash` (default), `merge` or `rebase` |
| `SEASONAL_VALIDATE_SAMPLE` | users checked in Starburst per validation, default 200 |
| Same as HER Revocation (`starburst_ids.py`): a personal login typed on the tab, or `STARBURST_USER` / `STARBURST_PASSWORD` (or `DB_NA_*`, `DB_CA_*`, `DB_EU_*`) | "All active users" |
| `SEASONAL_JIRA_EMAIL`, `SEASONAL_JIRA_TOKEN` | ticket checks and comments |
| `SEASONAL_SREINFRA_ID` | default `SREINFRA-1234` |
| `SEASONAL_LOCAL_STORE` | local testing: keep runs on disk instead of S3 |
| `SEASONAL_DRY_RUN=1` | local testing: stub everything |

The IP lookup reuses the SQS Queues tab's AWS client (`_sqs_monitor_client`): same identity and the same `ec2:DescribeInstances` permission it already uses for box counts (NA/NA2 pod role, EU/CA `<ENV>_DESTINATION_ROLE_ARN`). **Check live DevTools server** under the environment buttons tests it. If the lookup fails, PS types the IP.

## Local test

```bash
# terminal 1
python3 local/mock_jenkins.py
# terminal 2
export OPSHUB_LOCAL_NO_AUTH=1 SEASONAL_DRY_RUN=1 SEASONAL_LOCAL_STORE=/tmp/opshub_seasonal_runs \
       SEASONAL_JENKINS_URL=http://127.0.0.1:8099 SEASONAL_API_TOKEN_NA2=dummy
python3 server.py      # open http://localhost:8080 → Seasonal Email
```

In dry run the "repo" is `/tmp/opshub_seasonal_dryrun` and each PR is a JSON file in its `.prs/` folder. To see validation block a merge, create a run, then edit the generated script or CSV under `/tmp/opshub_seasonal_dryrun/prod-one-time-scripts/<date>/` and click **Validate Again** or **Merge to master**. Add `SEASONAL_AUTO_MERGE=1 SEASONAL_AUTO_TRIGGER=1` to see the fully automatic chain.
