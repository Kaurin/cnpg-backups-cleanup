```bash
# Delete backups older than 60 days from all namespaces
uv run python delete_old_backups.py

# Delete backups older than 30 days
uv run python delete_old_backups.py --days 30

# Dry run to preview deletions
uv run python delete_old_backups.py --dry-run

# Delete from specific namespace only
uv run python delete_old_backups.py --namespace production

# Increase verbosity
uv run python delete_old_backups.py --log-level DEBUG
```
