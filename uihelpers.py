import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, Gdk


def wire_text_dialog(dialog, text_views, focus_chain):
    """Add Ctrl+Enter submit and Tab focus cycling to multi-line text views."""
    def on_key_press(widget, event):
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)

        # Ctrl+Enter submits the dialog
        if ctrl and event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            dialog.response(Gtk.ResponseType.OK)
            return True

        # Tab / Shift+Tab cycles through focus_chain instead of typing a tab
        if event.keyval in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab):
            if focus_chain and widget in focus_chain:
                idx = focus_chain.index(widget)
                step = -1 if (shift or event.keyval == Gdk.KEY_ISO_Left_Tab) else 1
                for offset in range(1, len(focus_chain) + 1):
                    target = focus_chain[(idx + step * offset) % len(focus_chain)]
                    if target.get_sensitive() and target.get_visible():
                        target.grab_focus()
                        return True
        return False

    for tv in text_views:
        tv.connect("key-press-event", on_key_press)

    if text_views:
        text_views[0].grab_focus()
