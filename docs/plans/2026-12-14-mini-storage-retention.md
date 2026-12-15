---
status: DRAFT   # not reviewed; D-B decided 2026-12-15 (180-day cold export, Plan 801), D-C answered, D-A open; implementation may not start
created: 2026-12-14
related: docs/plans/340-forecast-evidence-capture.md, docs/plans/344-chwrr-evidence-archive-and-replay.md, docs/plans/archive/095-nwp-grid-archive-retention.md, docs/architecture-context.md (Data retention and cold storage)
scope: Swiss staging host (the Mac mini) disk growth. The Nepal host is a separate deployment and is not changed here.
---

# Mini storage: stop the disk from filling

## Why
The mini's data volume is 95 % full with 200 GB free (2026-12-14; was 260 GB free on 12-11). Owner on 12-11:
the data of `weather_forecasts` and `forecast_evidence_blobs` is not backed up, and a way to deal with their growth is needed.

## Measured 2026-12-14 (read-only queries on the mini, nothing changed)

| What | Size | Growth | Notes |
|---|---|---|---|
| `forecast_evidence_blobs` | 149 GB | about 2.2 GB/day | about 2,600 new blobs/day of about 870 kB. One snapshot per forecast (172,783 distinct for 179,494 references); model artifacts dedupe (570 distinct). |
| `weather_forecasts` | 108 GB | about 1.3 GB/day (104 to 108 GB in 3 days; re-measure) | 305 M rows, 522 cycles since 2026-07-03, one source (ICON-CH2-EPS). Plan 800 assumed 0.64 GB/day. |
| Prefect database | 66 GB | about 0.4 GB/day on average | 11 M task runs, 32 M task-run states, 10 GB events. No cleanup is configured. |
| Rest of the main database | about 40 GB | slow | hindcast values 11 GB, historical forcing 8 GB, observations 5 GB. |
| Docker images and build cache | 171 GB + 41 GB | none | 127 GB of images reclaimable, build cache not in use. |
| Raw NWP grid volume | 24.5 GB | pruned at 3 days | Plan 095 works. |
| Old pre-deploy dumps | 59 GB | none | in the home folder. |
| "Backup volume" folder | 166 GB | see D-C | `/Volumes/sapphire-backup` is a plain folder on the internal disk (no volume is mounted there); it holds one 177 GB dump from 2026-12-02. |

Growth that matters: about 4 GB/day in the database. At that rate 200 GB lasts roughly 45 days (late January 2027); the system gets unreliable well before 100 %.

## Constraints from the existing design (read before choosing)
- Evidence (the blobs, their forecasts and attestations) has a six-calendar-year floor after the forecast's valid time. Database triggers reject cleanup of evidence-linked rows. Plan 344 (cold tier and restore proof) is DRAFT and not implementable, so evidence cannot be deleted or moved today.
- `weather_forecasts`: the architecture says 180 days hot, then Parquet cold, then delete. The setting `weather_hot_days` exists, but no code reads it (grep of `src/`): the sweep was never built.
- Because the owner chose not to back these two tables up, any cold export would be the only copy. It must be verified (row counts and hashes) before the hot rows are deleted.

## Owner decisions needed (plain language)
- **D-A. Does the Swiss test host need the six-year evidence at all?** Evidence capture is a requirement for the Nepal publication. On the Swiss host it costs about 2.2 GB a day. Options: (1) keep it as is and give the host more disk; (2) keep evidence only for forecasts that are actually published, and stop capturing it for the rest on this host; (3) shorten the floor for this host only. Recommendation: (2) or (3) for the Swiss host, because nothing is published from it and the floor is a Nepal commitment. This needs a code and config change and a decision that the Swiss host is exempt.
- **D-B (owner answered 2026-12-15: yes, build the cold export with a 180-day window; written up as Plan 801).** How long must the Swiss host keep every weather forecast row online? The architecture says 180 days; 108 GB is about 120 days of data today. Recommendation: build the cold export the architecture already describes (Parquet, verified, then delete) with the 180-day window, so the table stops growing at about 150 GB.
- **D-C (owner answered 2026-12-14: remove the 177 GB dump only if the space is needed; this is a dev deployment and the data can be picked up again).** Trigger: delete it when free space on the mini falls below 150 GB, or earlier if a larger operation needs room. Until then keep it. T0 on the same day freed 185 GB (free space 201 to 386 GB): unused Docker images and build cache older than 7 days, old dumps from July to September, and the watchdog log trimmed. Original question: **the backup folder on the internal disk.** It holds one 177 GB dump and looks like backups have been writing to the internal disk since the backup SSD went missing. Decide whether to move it off the host, keep it, or remove it. This is the single biggest quick win (88 % of the free space) but it is a backup, so it is yours to decide. No agent deletes it.

## Tasks
- **T0 (no code, owner approves each, mini only).** Remove unused Docker images and the unused build cache (about 168 GB; images in use are kept). Decide D-C. Delete old pre-deploy dumps the owner no longer needs (59 GB). Expected result: free space above 400 GB, which buys months while T1 to T4 are built.
- **T1. Prefect cleanup.** Delete finished flow runs, task runs and old events older than a set age (start with 30 days) on a schedule, and set the events retention. Measure the database size before and after; a vacuum that returns space to the operating system is a separate, planned step because it needs temporary space. Exit: the Prefect database stays below 10 GB for 14 days.
- **T2. Cold export of `weather_forecasts` (D-B, decided 2026-12-15 at 180 days; designed in Plan 801, which replaces this task's design).** Monthly sweep: write Parquet for rows older than `weather_hot_days`, verify row counts and hash, only then delete the hot rows. The plain delete leaves dead space inside the table, so the reclaim step (partitioning by cycle month, or a rewrite during a planned window) is part of this task's design, not an afterthought. Exit: table size flat for 30 days; one cold month read back and compared.
- **T3. Evidence policy (D-A).** Depends on the owner's answer; if option 2 or 3, a small change that is limited to this host. If option 1, order disk and write the Plan 344 cold tier first. Exit: evidence growth on the Swiss host matches the decision.
- **T4. Disk alert.** The watchdog warns at 80 % and 90 % used and names the biggest contributor. Exit: a test that fires on a fake low-space reading.
- **T5. Re-measure.** 14 days after T0 to T4, repeat the table above and write the result into this plan.

## Finding 2026-12-15: deleted backup dumps are still held open (the 'missing terabytes')
`lsof +L1` on the mini shows 14 backup dumps that were deleted (by retention, and by hand) but are still open in the process that runs the Docker virtual machine (`com.apple.Virtualization.VirtualMachine`, up 24 days): the nightly dumps of 2026-11-19 to 12-01 and the 12-15 dump, 2.28 TB in total. Their space is not returned to the disk until that process closes them. This matches the 2026-08-12 observation (3.7 TB used, 288 GB visible). No process inside the VM holds them (scanned with a privileged container using the host process namespace); dropping the VM's inode cache and recreating the backup container did not release them.
- Consequence: deleting dumps (retention or by hand) does not free disk on this host until Docker Desktop is restarted. Restarting Docker Desktop returns the space at once; the containers come back by themselves (restart policy unless-stopped). Docker Desktop cannot be started from an SSH session (macOS refuses to launch a GUI app there), so the restart is done at the machine or by screen sharing.
- Open: whether the leak recurs with every prune of the nightly dump (the bind mount of the backup folder into the VM). After the restart, run one backup and one prune, then re-check `lsof +L1`; if the held files come back, move the dump target to a place the VM does not share through the file-sharing layer (named volume or a mounted external disk) before relying on retention.
- T0 order after this finding: restart Docker Desktop first (frees up to 2.28 TB), then re-measure everything above, because every free-space number in this plan is understated until then.

## Not in scope
Nepal host, backups of the two tables (owner decision), moving to a larger disk (an option under D-A, not decided here).

## Risks
- Deleting rows in PostgreSQL does not give disk space back. Every task above that deletes must say how the space is reclaimed.
- The cold export is the only copy. Never delete before the verification step.
- Vacuum or rewrite of a 100 GB table needs free space equal to the table; do it only after T0.
