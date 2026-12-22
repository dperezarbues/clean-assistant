# RC 2026-12-22 — branch audit

Base: `2514c8a` (feat/live-tail-seq, the build deployed on the Pi). Branch: `rc/2026-12-22`.

Method: `git cherry -v 2514c8a <branch>` for every local branch, every `fork/*` and every
`origin/*`. Where the patch-id differed (`+`), the commit was matched to its rebased copy in
2514c8a and compared with `git range-diff` (only lines a patch adds/removes, context ignored).
Merge commits on deploy/2026-12-18 were checked with `git show --remerge-diff` for hand-made
changes. Result: **every feature branch is already fully contained in 2514c8a; nothing had to
be cherry-picked.** The RC is 2514c8a plus this note.

## Commits not patch-id-equal to 2514c8a

| Branch(es) | Commit | Copy in 2514c8a | Verdict | Reason |
|---|---|---|---|---|
| feat/ai-obstacle-photos, deploy/2026-12-18, fork/feat/ai-obstacle-photos, fork/deploy/2026-12-18 | dc21a04 AI obstacle photos | 090d95b (+ 9fb2f6a note renumber) | already in | range-diff: only the `_ui_prefs` line differs (copy also keeps live_trail_mqtt/frame_capture/fast_pose). aiobjects.py and test_ai_objects.py differ from dc21a04 only by the notes/30 renumber. |
| feat/fast-pose | 8df2fb0 trail 10000 pts / <=1000 to web | 8c7b625 | already in | range-diff: context only. |
| feat/learned-spots | 4c495ed spots wiring in app | dd3b55d | already in | range-diff: context only. |
| feat/learned-spots | 3c97e50 spots map layer | fbc82c9 | already in | range-diff: context only. |
| feat/robot-notices | 8fe5d5f robot notices channel | 1de1ad2 | already in | range-diff: only the `_ui_prefs` line (copy also keeps ai_objects_mqtt). |
| deploy/2026-12-18 (+ fork copy) | f6eeb4a, 94c9c41, 1a585ff (merges) | — | already in | remerge-diff: f6eeb4a only resolves the prefs/endpoint conflict keeping both sides; the other two are clean merges. |
| origin/main, origin/legacy-backend | 7336df2, 1c45c49, c3008ac, 58b6542, 1e07b72, 8acdff6, fb18dc8, 9dc0314, 8835a6d, 49c45a6, 7514f5b, 0fb4308, 13e5da6, 24dc58e (upstream v0.38.2–v0.38.3) | — | **not brought in** | Upstream (miguelsg29) work after the fork point 232e1ff, not a feature branch. Includes behaviour changes (UI_PASSWORD, login robot-identity check / MQTT_NODE, discovery device block, legacy keepalive, pause #37). Needs its own upstream-sync task, not an RC merge. |

## Branches whose commits are all patch-id-equal (`-`) or ancestors of 2514c8a

| Branch | Ahead of 2514c8a | Verdict |
|---|---|---|
| feat/zone-clean-ha, fork/feat/zone-clean-ha | 1 (21e29b1 = 92f6049) | already in |
| fix/drop-zone-set-area-resend, fork/… | 1 (13e296c = 11cfbdf) | already in |
| feat/fast-pose (other commit) | 1 (b334d1c = f13c4b1) | already in |
| feat/learned-spots (other 3) | 3 (484ceb7, a247fe0, fc671f1 = 0b29360, 3d5b5bc, ecb4090) | already in |
| deploy/2026-12-18 (other 2) | 2 (13e296c, 21e29b1 = 11cfbdf, 92f6049) | already in |
| feat/pose-frame-capture, feat/live-trail-mqtt, feat/live-tail-seq, feat/sched-a/b/d/e/f, feat/schedule-design, feat/schedules, feat/once-done, feat/ontime-roomdefaults, fix/realrobot-zone-and-pause, deploy/2026-12-20, deploy/learned-spots, deploy/trail-density, main, main-rebased, and all their fork/* copies, fork/main, fork/legacy-backend, fork/feat/fast-pose | 0 | ancestors of 2514c8a |

Trial merges of each branch into the RC conflict (add/add of the same files after rebasing), but
none would add content; that is expected for rebased duplicates.

## Feature flags (prefs in backend/app.py, unchanged from 2514c8a)

| Pref | Default | Feature |
|---|---|---|
| ai_objects_mqtt | off | AI obstacle photo as HA image entity |
| live_trail_mqtt | off | live route + cleaned area on MQTT |
| frame_capture | off | passive syn_no_cache frame capture |
| fast_pose | **on** | 7090 fast pose (deployed default, kept) |
| robot_notices | off | robot→CA notice channel |
| resend_before_clean | off | re-send zone set_area before a clean |
| spots_enabled | **on** | learned spots evidence/UI (passive, no robot commands) |
| spots_zone_action | off | spot → zone action |
| map_image_live | off | live map image on MQTT |
| once_autoclean_days | 0 | auto-delete finished once plans |

## Tests

`python tests/run.py` (venv with requirements.txt + httpx): **40/40 passed**.
