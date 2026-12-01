# Evidence-bound workflow plan

Read this only when compiling or reviewing a reusable workflow. The source is one stopped Recorder session, on one device. All actual action events must be accounted for. Do not turn conversation descriptions into invented event IDs.

## Record the evidence in order

For each transition collect:
1. Fresh full snapshot of source state. Register target from actual image if needed. If asset learning takes time, capture a fresh pre-action snapshot.
2. Find with all=true, unique result, threshold chosen from actual evidence. Preserve find event and reference.
3. Click the resulting current reference once, with explicit short max age.
4. Wait changed against the pre-frame (bounded timeout).
5. Take a separate full destination snapshot. Inspect actual pixels and annotate the snapshot event with state, observation, verification=PASS. A wait success is not semantic verification.

Use distinctive stable state marker regions, separate from action target templates. State markers must uniquely match their own positive historical frames and not match other states (including wait result frames).

## Exact plan shape

Illustrative placeholders only: replace every ID and ROI with real recorded evidence. This example defines one transition. JSON field names are exact.

```json
{
  "name": "Open settings",
  "goal": "Open the intended settings page",
  "states": [
    {"id":"home","label":"Home","event_id":"ACTUAL_PRE_SNAPSHOT_EVENT","region":[10,20,110,60],"threshold":0.98},
    {"id":"settings","label":"Settings","event_id":"ACTUAL_POST_SNAPSHOT_EVENT","region":[20,30,140,70],"threshold":0.98}
  ],
  "steps": [
    {
      "from":"home","to":"settings",
      "pre_event_id":"ACTUAL_PRE_SNAPSHOT_EVENT",
      "find_event_id":"ACTUAL_FIND_EVENT",
      "action_event_id":"ACTUAL_CLICK_EVENT",
      "wait_event_id":"ACTUAL_WAIT_EVENT",
      "post_event_id":"ACTUAL_POST_SNAPSHOT_EVENT",
      "annotation_id":"ACTUAL_PASS_ANNOTATION"
    }
  ],
  "excluded_actions":[]
}
```

Exclusions use {event_id,reason}; they cannot conceal actions in or between selected transitions. A recovery plan cannot exclude any action. States must be connected; no repeated action IDs, unsupported actions or ambiguous state/target evidence. Source limits: up to 1000 events/annotations, 20 states/steps, 64 KiB plan. Regions are half-open [x1,y1,x2,y2] in actual full-frame coordinates.

## Script steps

A step may replace the recorded transition with an external script for state-machine segments (e.g. combat) that cannot be replayed as fixed actions:

```json
{
  "from":"battle-start","to":"battle-won",
  "script":{"name":"czn-combat","sha256":"<64hex>","timeout_seconds":600,"post_timeout_seconds":30},
  "annotation_id":"ACTUAL_PASS_ANNOTATION_ON_DESTINATION_STATE_SNAPSHOT"
}
```

Store the script first with `vision_script_put {source}` (or CLI `vision script put --file x.py`); the plan references it by SHA-256 and Builder verifies the stored bytes match. The step's PASS annotation must sit on the destination state's defining snapshot event. Script steps consume no action events, may sit at any position in the step list, and chain by state only. At runtime the script runs as a bounded subprocess (context JSON on stdin, one result JSON line on stdout; see vision_app/script_sdk.py) and the destination state guard still verifies the outcome — a script cannot pass by assertion. Changing a script means putting the new bytes and rebuilding the plan; recorded evidence is untouched. Script steps are legacy-runtime only in v1 (not portable-proof eligible).

Use `vision_workflow_build {session_id,plan}`, then inspect/validate the returned immutable workflow_id. CLI: `vision workflow build --session SID --plan plan.json`. Never edit the published bundle. A changed plan produces a new content-addressed ID.

## Qualification and promotion

Use actual observed Android package, version_code, rotation, locale, ui_mode and device to qualify; no invented profile. Preflight verifies initial state/first target without clicking. Run once with a unique run_<32 lowercase hex> ID; a complete live run is required for registry registration. Use same goal and actual parent endpoint guards for replacement versions. Activate explicitly with current generation. See [workflow playbook](workflow.md) and [transport](transport.md).

## Phase 8 composition and Recovery anchor
A recorded transition supplies pre/find/action/wait/post event IDs directly; the Agent must still inspect the post-frame and annotate PASS. Builder v1 requires changed-wait evidence. An image-mode transition is interactive only. A swipe step has no transition receipt: record it with session primitives (snapshot, find, swipe, changed-wait, snapshot) and reference the swipe event as the step's action_event_id. The swipe's recorded start must lie inside the uniquely found target's device bbox; Builder compiles the recorded displacement (to − from) and duration, and runtime replays them from the live target center, never from historical coordinates. A click ripple or animation can satisfy full-screen changed before the destination is visible: use a relevant changed ROI and bounded settle within the timeout, and never substitute a later frame into an existing wait receipt. If Builder rejects, retain the failed source and record a genuinely new path.

For recovery, the first session snapshot is the reconciliation anchor and must be annotated before action. The state marker event in the Builder plan must be an actual selected path pre/post snapshot, not an earlier anchor unless that anchor is also the selected pre-event. For example, anchor A -> annotation PASS -> learn target -> transition returns pre B/find C/click D/wait E/post F -> annotation PASS on F. Use anchor A and its annotation in reconciliation; use B for the initial state marker and pre_event_id. The builder checks that anchor and path-start classifications agree. No evidence rewriting.
