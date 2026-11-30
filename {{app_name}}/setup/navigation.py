"""What the desk's own navigation offers on a single-app site.

The framework puts Flow in the sidebar and on the dock's tray wherever the client may read a
``Flow Session``.  On a site that exists to run one application the assistant is a door to a room
nobody has business in, so it is withdrawn from the boot payload — for everyone, the
Administrator included, which no permission row can do.

To put Flow back, remove the ``extend_bootinfo`` entry from ``hooks.py``.
"""

import frappe

# The doctype the Flow launcher asks about before it draws its button.  Withdrawing it from the
# boot payload hides the button; it changes no server-side permission.
FLOW_DOCTYPE = "Flow Session"


def trim_bootinfo(bootinfo) -> None:
	readable = bootinfo.get("user", {}).get("can_read")

	if readable and FLOW_DOCTYPE in readable:
		readable.remove(FLOW_DOCTYPE)
