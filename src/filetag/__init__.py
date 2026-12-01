"""filetag: describe, tag and find files with local or remote AI models.

One distribution with the parts ``protocol`` (job and result format),
``core`` (controller: scan, database, transport, flat view), ``worker``
(media analysis on this or another host) and ``providers`` (profiles of the
model backends). The role of a host - controller, worker or both - is set by
its configuration, not by what is installed.
"""
__version__ = "0.10.0"
