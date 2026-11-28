# 2026-11-28 — A folder move into a shared drive took an alias for the person

- **Symptom:** found in review (SwiftGamGui's port of roadmap 4.8), not live. Typing a person's alias in "Move a folder into a
  shared drive" would read as "isn't a Manager of that shared drive" and refuse a real Manager, and the folder count would put
  the person's own files under someone else in the domain.
- **Cause:** `_folder_moves` compared the typed address with the drive members' and file owners' addresses, which Google gives
  by the primary. Nothing resolved the typed address first. The mock also read the folder's owner before the target drive,
  the reverse of GAM's order (`_getDriveFileParentInfo` runs before any file), and answered an unknown drive with exit 50
  where GAM gives 51.
- **Why not caught:** every test typed the primary address. The mock's order matched the order the code was written in, not
  GAM's source.
- **Fix:** the preview resolves the person with `primary_address` and refuses an alias, naming the primary. It also refuses a
  person no one has, and an account it couldn't read, as unknown (invariant 10). The mock reads the drive first and gives
  GAM's exit 51 "Not Performed: shareddriveparentid". The count's outside names drop control and format characters.
- **Prevention:** `test_an_alias_typed_for_the_person_is_refused_and_names_their_primary`,
  `test_a_person_no_one_has_or_whose_account_cant_be_read_is_refused` and
  `test_an_unknown_drive_is_gam_s_not_performed_before_any_file` in `tests/test_shared_drives.py`.
