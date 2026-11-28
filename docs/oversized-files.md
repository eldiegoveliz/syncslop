# Automatic exclusions for large files

The scheduler option `--ignore-oversized` excludes paths larger than 600,000,000 bytes from automatic synchronization. The scheduler records each excluded path in `ignored_large_files` in `scheduler.sqlite`. Local file contents remain unchanged.

Exclusions survive restarts. Later edits or deletions at an excluded path remain local, even if the file becomes smaller. The scheduler also preserves enclosing directories when deletion would affect an excluded file. Other files in those directories can still synchronize.

A new oversized file is excluded when the coordinator reports that it exceeds the transfer limit. Files already known to exceed the limit in the baseline are excluded before the coordinator attempts deletion or transfer. Identifying a new large file can still require a metadata inspection and hashing on its source device.

The option does not change the batch-size limit, bypass deletion approval, or remove existing exclusions when disabled. Removing an exclusion requires review of both device copies and the baseline before the path is scheduled again.
