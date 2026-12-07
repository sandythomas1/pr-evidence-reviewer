"""Local review history (#27): succeeded reviews kept in SQLite under the runner's data dir.

Framework-free. `store.HistoryStore` is the synchronous SQLite layer, `service.ReviewHistory` the
async facade the app and the job runner use.
"""
