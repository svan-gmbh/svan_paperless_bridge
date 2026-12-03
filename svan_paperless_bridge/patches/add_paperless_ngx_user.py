"""Create the user "Paperless NGX" that saves the changes the webhook takes over from
Paperless NGX (see paperless_user.py). New installs get it from after_install.
"""

from svan_paperless_bridge.paperless_user import ensure_paperless_user
from svan_paperless_bridge.utils.patch_helpers import tracert


def execute():
	tracert(f"START {__file__}")
	ensure_paperless_user()
	tracert(f"END {__file__}")
