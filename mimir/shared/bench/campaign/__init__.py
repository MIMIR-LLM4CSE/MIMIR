"""A bench's campaigns, the ratchet over trials: ``setup`` measures the baseline as trial 0,
``try_trial`` snapshots, builds, runs, checks and judges, ``decide`` keeps or reverts,
``status`` reads it back. Records are files of the bench's directory, and every answer is a
``replies`` one. A module per step, each importing only those before it: ``records``,
``outside``, ``doctor``, ``trial``, ``launch``, ``gain``, ``judging``, ``baseline``,
``tries``, ``configure``, ``decisions``, ``reading``. What others use is named here."""

from .decisions import DECISIONS, decide, restore_files
from .gain import campaign_gain, curve, to_start
from .launch import no_profile_running
from .outside import outside_left, outside_untouched
from .reading import VIEWS, previous, status
from .records import WARN_BYTES, Bench
from .configure import STEPS, setup
from .trial import DRAW_TIMEOUT_S
from .tries import settle, try_trial

__all__ = ["DECISIONS", "DRAW_TIMEOUT_S", "STEPS", "VIEWS", "WARN_BYTES", "Bench", "campaign_gain", "curve", "decide",
           "no_profile_running", "outside_left", "outside_untouched", "previous", "restore_files", "settle", "setup",
           "status", "to_start", "try_trial"]
