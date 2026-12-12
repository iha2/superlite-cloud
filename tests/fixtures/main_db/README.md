# main_db: a database written by origin/main

Built with origin/main at 4be3ea3330e38cab24880bb1c8fb7c1241d8f663 ("Merge pull request #9 from iha2/superlite-4.4.0"),
using main's own CLI, REST API, Store, Vault and Engine (see make_fixture.py):

    git worktree add <scratch>/main origin/main
    PYTHONPATH=<scratch>/main/src .venv/bin/python tests/fixtures/main_db/make_fixture.py <out>
    cp <out>/data/slcloud.db <out>/master_key <out>/fixture.json tests/fixtures/main_db/

- slcloud.db: WAL checkpointed, so the file alone is the whole database.
- master_key: SLCLOUD_MASTER_KEY of that install (decrypts the vault key).
- fixture.json: task ids by state and the plaintext tokens/password main printed (test-only secrets).

Used by tests/regression/test_upgrade_from_main.py. Regenerating changes every id and token.
