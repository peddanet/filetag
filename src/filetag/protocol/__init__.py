"""Job and result format exchanged between the filetag controller and a worker.

The format is versioned independently of the package version: a worker
refuses a job whose ``protocol`` number it does not know.
"""
from filetag import __version__
from filetag.protocol.caption import Caption
from filetag.protocol.errors import ProtocolError
from filetag.protocol.job import Job
from filetag.protocol.result import Result

PROTOCOL_VERSION = 1

__all__ = ["Caption", "Job", "PROTOCOL_VERSION", "ProtocolError", "Result", "__version__"]
