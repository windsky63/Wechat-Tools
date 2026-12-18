"""Resolve exclusion IDs; display metadata never participates in filtering."""


def excluded_ids(entries):
    if not isinstance(entries, (list, tuple)):
        raise ValueError('exclude_senders must be a list')
    result = set()
    for entry in entries:
        username = entry.get('username') if isinstance(entry, dict) else entry
        if not isinstance(username, str) or not username.strip():
            raise ValueError('exclude_senders entries require a nonempty username (member ID)')
        result.add(username)
    return result


def blocked_senders(cfg, group):
    return excluded_ids(cfg['summary'].get('exclude_senders', [])) | excluded_ids(group.get('exclude_senders', []))
