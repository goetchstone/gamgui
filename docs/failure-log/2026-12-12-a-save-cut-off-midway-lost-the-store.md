# 2026-12-12 — A save cut off midway lost the store; a linked setup folder made its target ours

- **Symptom:** found in review (an outside model's read of `core/`), not live. Signature templates and onboarding roles
  were saved by writing the file in place: a quit, crash or full disk partway left a cut-off file, the next load set it
  aside as unreadable, and the screen started from the seed, so the operator's saved templates or roles were gone from
  it (a full disk lost them outright: the old file was already truncated). Separately, the fresh-setup folder was made
  and checked by path: with a symlink in its place, `_is_managed` took the link's target for our staging folder, so
  importing the operator's own GAM folder wiped its credential files.
- **Cause:** `SignatureStore._save` and `RunbookStore._save` used `Path.write_text`; the other stores (schedules, roster
  maps, offboarding templates) already wrote a temp file and renamed it. `managed_setup_dir` used `mkdir` and `chmod`,
  which follow a link, and returned the path for `_fs_id` to `stat` through it.
- **Why not caught:** no test failed a save partway, and no test put a link where the setup folder goes. A same-user
  process that can plant the link can also read and delete those files, so it crossed no boundary in SECURITY.md, but
  the wipe deleting files the operator kept is the class invariant 5's history warns about.
- **Fix:** `paths.write_private` writes a `0600` temp file in the same folder, syncs it and renames it over the store;
  both stores save through it (a store file that is itself a link is now replaced by a plain file, not written
  through). `managed_setup_dir` checks the folder and GamGUI's data folder holding it without following either
  (`lstat`; review found the parent case by running it) and refuses a link or a non-folder (RuntimeError, which
  every caller treats as "no folder of ours": nothing offered, nothing wiped); the fresh-setup screen says so in
  fixed words instead of a 500.
- **Prevention:** `test_a_save_that_dies_midway_leaves_the_last_one_whole` (tests/test_onboarding.py, both stores) and
  `test_a_linked_setup_folder_is_refused_and_what_it_points_at_is_never_wiped` and
  `test_a_linked_data_folder_makes_no_setup_folder_ours` (tests/test_setup_web.py); each fails on the old code.
