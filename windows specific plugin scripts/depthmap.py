#!/usr/bin/env python3
import os
import sys
import json
import subprocess
import tempfile
from pathlib import Path
import locale
import gettext

import gi
gi.require_version('Gimp', '3.0')
from gi.repository import Gimp
gi.require_version('GimpUi', '3.0')
from gi.repository import GimpUi
gi.require_version('Gegl', '0.4')
from gi.repository import Gegl
from gi.repository import GObject
from gi.repository import GLib
from gi.repository import Gio
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk
gi.require_version('Gdk', '3.0')
from gi.repository import Gdk

PLUGIN_NAME = "python-fu-depthmap"
LOCALE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), 'locale'))

if hasattr(locale, "bindtextdomain"):
    locale.bindtextdomain(PLUGIN_NAME, LOCALE_DIR)
gettext.bindtextdomain(PLUGIN_NAME, LOCALE_DIR)
gettext.textdomain(PLUGIN_NAME)

def _(message): return gettext.gettext(message)
def N_(message): return message

import uihelpers

VENV_PYTHON = r"C:\gimp-ai-venv\Scripts\python.exe"
WORKER_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "depthmap_worker.py")

MODEL_CONFIGS = ("vits", "vitb", "vitl")
VARIANT_LABELS = {
    'vits': _('vits (small)'),
    'vitb': _('vitb (base)'),
    'vitl': _('vitl (large)'),
}

CONFIG_DIR = Path(os.path.join(os.environ.get('HOME', str(Path.home())),
                               '.config', 'gimp-plugins', 'depthmap'))
CONFIG_FILE = CONFIG_DIR / 'config.json'

def load_saved():
    default = {
        "variant": "vits",
        "download_if_missing": True,
        "output": "grayscale",
        "max_side": 1024,
        "invert": False,
        "export_3d": False,
        "stereo_max_shift": 24,
        "stereo_output": "side_by_side",
    }
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            default.update({k: v for k, v in data.items() if k in default})
    except Exception:
        pass
    return default

def save_config(cfg):
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass

def paste_layer_aligned(image, target_layer, source_layer):
    selection = image.get_selection()
    result = selection.bounds(image)
    non_empty = result[1] if len(result) == 6 else result[0] if result else False
    saved_channel = None
    if non_empty:
        saved_channel = selection.save(image)
        Gimp.Selection.none(image)
    Gimp.edit_copy([source_layer])
    floating_sel = Gimp.edit_paste(target_layer, False)
    if floating_sel:
        Gimp.floating_sel_anchor(floating_sel[0])
    if saved_channel is not None:
        image.select_item(Gimp.ChannelOps.REPLACE, saved_channel)
        image.remove_channel(saved_channel)

def export_layer_png(image, layer, path):
    width = image.get_width()
    height = image.get_height()
    tmp_img = Gimp.Image.new(width, height, Gimp.ImageBaseType.RGB)
    tmp_layer = Gimp.Layer.new(tmp_img, layer.get_name(), width, height,
                               Gimp.ImageType.RGBA_IMAGE, 100.0,
                               Gimp.LayerMode.NORMAL)
    tmp_img.insert_layer(tmp_layer, None, 0)
    selection = image.get_selection()
    result = selection.bounds(image)
    non_empty = result[1] if len(result) == 6 else result[0] if result else False
    saved_channel = None
    if non_empty:
        saved_channel = selection.save(image)
        Gimp.Selection.none(image)
    Gimp.edit_copy([layer])
    floating_sel = Gimp.edit_paste(tmp_layer, False)
    if floating_sel:
        Gimp.floating_sel_anchor(floating_sel[0])
    if saved_channel is not None:
        image.select_item(Gimp.ChannelOps.REPLACE, saved_channel)
        image.remove_channel(saved_channel)
    Gimp.file_save(Gimp.RunMode.NONINTERACTIVE, tmp_img,
                   Gio.File.new_for_path(str(path)), None)
    Gimp.Image.delete(tmp_img)

def make_depth_layer(image, drawable, png_path, layer_name):
    imported = Gimp.file_load(Gimp.RunMode.NONINTERACTIVE,
                              Gio.File.new_for_path(str(png_path)))
    if not imported:
        raise RuntimeError(_("Failed to load the depth map file."))
    source = imported.get_layers()[0]
    layer = Gimp.Layer.new(image, layer_name,
                           image.get_width(), image.get_height(),
                           Gimp.ImageType.RGBA_IMAGE, 100.0,
                           Gimp.LayerMode.NORMAL)
    image.insert_layer(layer, drawable.get_parent(),
                       image.get_item_position(drawable))
    paste_layer_aligned(image, layer, source)
    Gimp.Image.delete(imported)
    image.active_layer = layer
    return layer

def _run_worker(job_dict):
    temp_dir = Path(tempfile.gettempdir())
    job_path = temp_dir / f"gimp_depthmap_job_{os.getpid()}.json"
    try:
        job_path.write_text(json.dumps(job_dict), encoding="utf-8")
        proc = subprocess.Popen(
            [VENV_PYTHON, WORKER_SCRIPT, str(job_path)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace"
        )
        out_lines = []
        for line in proc.stdout:
            out_lines.append(line)
            if line.strip():
                Gimp.progress_set_text(line.strip()[:80])
                Gimp.progress_pulse()
        proc.wait()
        if proc.returncode != 0:
            raise RuntimeError("".join(out_lines[-15:]))
    finally:
        if job_path.exists():
            os.remove(job_path)

def export_3d_chooser():
    chooser = Gtk.FileChooserDialog(
        title=_("Export 3D Photo (Facebook)"),
        transient_for=None,
        action=Gtk.FileChooserAction.SAVE)
    chooser.add_buttons(_("_Cancel"), Gtk.ResponseType.CANCEL,
                        _("_Save"), Gtk.ResponseType.ACCEPT)
    chooser.set_do_overwrite_confirmation(True)
    chooser.set_current_name("3d_photo.jpg")
    result = None
    if chooser.run() == Gtk.ResponseType.ACCEPT:
        chosen = Path(chooser.get_filename())
        if chosen.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp',
                                     '.bmp', '.tif', '.tiff', '.gif'):
            chosen = chosen.with_suffix('')
        result = chosen
    chooser.destroy()
    display = Gdk.Display.get_default()
    if display is not None:
        display.flush()
    return result

def depthmap_dialog(config):
    saved = load_saved()
    dialog = Gtk.Dialog(title=_("Depth Map"), transient_for=None)
    dialog.add_buttons(_("_Cancel"), Gtk.ResponseType.CANCEL,
                       _("_OK"), Gtk.ResponseType.OK)
    dialog.set_default_size(520, 250)
    dialog.set_resizable(True)

    grid = Gtk.Grid()
    grid.set_border_width(12)
    grid.set_row_spacing(6)
    grid.set_column_spacing(8)
    dialog.get_content_area().add(grid)

    row = 0
    variant_label = Gtk.Label.new_with_mnemonic(_("Depth Anything V2 _Variant:"))
    variant_label.set_halign(Gtk.Align.START)
    variant_combo = Gtk.ComboBoxText()
    for key in MODEL_CONFIGS:
        variant_combo.append(key, VARIANT_LABELS[key])
    variant_combo.connect("changed", lambda cb: config.set_property("variant", cb.get_active_id() or "vits"))
    grid.attach(variant_label, 0, row, 1, 1)
    grid.attach(variant_combo, 1, row, 1, 1)
    row += 1

    download_check = Gtk.CheckButton.new_with_mnemonic(_("_Download if missing"))
    download_check.connect("toggled", lambda cb: config.set_property("download_if_missing", cb.get_active()))
    grid.attach(download_check, 1, row, 1, 1)
    row += 1

    output_label = Gtk.Label.new_with_mnemonic(_("_Output:"))
    output_label.set_halign(Gtk.Align.START)
    output_combo = Gtk.ComboBoxText()
    output_combo.append("grayscale", _("Grayscale"))
    output_combo.append("colored", _("Colored (inferno)"))
    output_combo.append("both", _("Both"))
    output_combo.connect("changed", lambda cb: config.set_property("output", cb.get_active_id() or "grayscale"))
    grid.attach(output_label, 0, row, 1, 1)
    grid.attach(output_combo, 1, row, 1, 1)
    row += 1

    max_label = Gtk.Label.new_with_mnemonic(_("_Max side (px):"))
    max_label.set_halign(Gtk.Align.START)
    max_adj = Gtk.Adjustment.new(1024, 256, 4096, 1, 64, 0)
    max_spin = Gtk.SpinButton(adjustment=max_adj, climb_rate=1.0, digits=0)
    max_spin.connect("value-changed", lambda spin: config.set_property("max_side", spin.get_value_as_int()))
    grid.attach(max_label, 0, row, 1, 1)
    grid.attach(max_spin, 1, row, 1, 1)
    row += 1

    invert_check = Gtk.CheckButton.new_with_mnemonic(_("_Invert (for lens blur)"))
    invert_check.connect("toggled", lambda cb: config.set_property("invert", cb.get_active()))
    grid.attach(invert_check, 1, row, 1, 1)
    row += 1

    export_check = Gtk.CheckButton.new_with_mnemonic(_("Export as _3D photo (Facebook)"))
    export_check.connect("toggled", lambda cb: config.set_property("export_3d", cb.get_active()))
    grid.attach(export_check, 1, row, 1, 1)

    variant_combo.set_active_id(saved.get("variant") or "vits")
    download_check.set_active(bool(saved.get("download_if_missing")))
    output_combo.set_active_id(saved.get("output") or "grayscale")
    max_spin.set_value(int(saved.get("max_side") or 1024))
    invert_check.set_active(bool(saved.get("invert")))
    export_check.set_active(bool(saved.get("export_3d")))

    config.set_property("variant", variant_combo.get_active_id() or "vits")
    config.set_property("download_if_missing", download_check.get_active())
    config.set_property("output", output_combo.get_active_id() or "grayscale")
    config.set_property("max_side", max_spin.get_value_as_int())
    config.set_property("invert", invert_check.get_active())
    config.set_property("export_3d", export_check.get_active())

    uihelpers.wire_text_dialog(dialog, [], [variant_combo, download_check, output_combo, max_spin, invert_check, export_check])
    dialog.show_all()
    variant_combo.grab_focus()
    response = dialog.run()
    dialog.destroy()
    display = Gdk.Display.get_default()
    if display is not None:
        display.flush()
    if response != Gtk.ResponseType.OK:
        return False

    persist = load_saved()
    persist.update({
        "variant": config.get_property("variant"),
        "download_if_missing": bool(config.get_property("download_if_missing")),
        "output": config.get_property("output"),
        "max_side": int(config.get_property("max_side")),
        "invert": bool(config.get_property("invert")),
        "export_3d": bool(config.get_property("export_3d")),
    })
    save_config(persist)
    return True

def depthmap_func(procedure, run_mode, image, drawables, config, data):
    if run_mode == Gimp.RunMode.INTERACTIVE:
        GimpUi.init(PLUGIN_NAME)
        if not depthmap_dialog(config):
            return procedure.new_return_values(Gimp.PDBStatusType.CANCEL, GLib.Error())

    export_3d = bool(config.get_property("export_3d"))
    export_base = None
    if export_3d:
        configured = config.get_property("export_3d_path").strip()
        if run_mode == Gimp.RunMode.INTERACTIVE and not configured:
            export_base = export_3d_chooser()
            if export_base is None:
                return procedure.new_return_values(Gimp.PDBStatusType.CANCEL, GLib.Error())
        elif configured:
            export_base = Path(configured)
        else:
            return procedure.new_return_values(
                Gimp.PDBStatusType.EXECUTION_ERROR,
                GLib.Error(_("3D photo export needs a target path.")))

    if not drawables:
        return procedure.new_return_values(Gimp.PDBStatusType.EXECUTION_ERROR, GLib.Error(_("No drawable provided.")))

    Gimp.context_push()
    image.undo_group_start()

    temp_dir = Path(tempfile.gettempdir())
    input_path = temp_dir / f"gimp_depthmap_input_{os.getpid()}.png"
    output_gray = temp_dir / f"gimp_depthmap_output_gray_{os.getpid()}.png"
    output_color = temp_dir / f"gimp_depthmap_output_color_{os.getpid()}.png"

    try:
        Gimp.progress_init(_("Saving layer for depth estimation..."))
        export_layer_png(image, drawables[0], input_path)

        output_mode = config.get_property("output")
        color_jpg = str(export_base) + '.jpg' if (export_3d and export_base) else None
        depth_jpg = str(export_base) + '_depth.jpg' if (export_3d and export_base) else None

        Gimp.progress_set_text(_("Estimating depth (this may take time)..."))
        Gimp.progress_pulse()
        _run_worker({
            "mode": "depth",
            "input_path": str(input_path),
            "output_gray": str(output_gray),
            "output_color": str(output_color) if output_mode in ("colored", "both") else None,
            "variant": config.get_property("variant"),
            "download_if_missing": bool(config.get_property("download_if_missing")),
            "max_side": int(config.get_property("max_side")),
            "invert": bool(config.get_property("invert")),
            "export_color_jpg": color_jpg,
            "export_depth_jpg": depth_jpg,
        })

        Gimp.progress_set_text(_("Loading depth layer..."))
        drawable = drawables[0]
        make_depth_layer(image, drawable, output_gray, _("Depth (grayscale)"))
        if output_mode in ("colored", "both") and output_color.exists():
            make_depth_layer(image, drawable, output_color, _("Depth (colored)"))
        if color_jpg and depth_jpg:
            Gimp.message(_("3D photo saved:\n%s\n%s") % (color_jpg, depth_jpg))

        Gimp.displays_flush()
    except Exception as e:
        Gimp.message(_("An unexpected error occurred: %s") % e)
        return procedure.new_return_values(Gimp.PDBStatusType.EXECUTION_ERROR, GLib.Error(str(e)))
    finally:
        for p in (input_path, output_gray, output_color):
            if p is not None and p.exists():
                os.remove(p)

    image.undo_group_end()
    Gimp.context_pop()
    return procedure.new_return_values(Gimp.PDBStatusType.SUCCESS, GLib.Error())

def stereo_dialog(config):
    saved = load_saved()
    dialog = Gtk.Dialog(title=_("Stereo Views"), transient_for=None)
    dialog.add_buttons(_("_Cancel"), Gtk.ResponseType.CANCEL,
                       _("_OK"), Gtk.ResponseType.OK)
    dialog.set_default_size(520, 280)
    dialog.set_resizable(True)

    grid = Gtk.Grid()
    grid.set_border_width(12)
    grid.set_row_spacing(6)
    grid.set_column_spacing(8)
    dialog.get_content_area().add(grid)

    row = 0
    variant_label = Gtk.Label.new_with_mnemonic(_("Depth Anything V2 _Variant:"))
    variant_label.set_halign(Gtk.Align.START)
    variant_combo = Gtk.ComboBoxText()
    for key in MODEL_CONFIGS:
        variant_combo.append(key, VARIANT_LABELS[key])
    variant_combo.connect("changed", lambda cb: config.set_property("variant", cb.get_active_id() or "vits"))
    grid.attach(variant_label, 0, row, 1, 1)
    grid.attach(variant_combo, 1, row, 1, 1)
    row += 1

    download_check = Gtk.CheckButton.new_with_mnemonic(_("_Download if missing"))
    download_check.connect("toggled", lambda cb: config.set_property("download_if_missing", cb.get_active()))
    grid.attach(download_check, 1, row, 1, 1)
    row += 1

    max_label = Gtk.Label.new_with_mnemonic(_("_Max side (px):"))
    max_label.set_halign(Gtk.Align.START)
    max_adj = Gtk.Adjustment.new(1024, 256, 4096, 1, 64, 0)
    max_spin = Gtk.SpinButton(adjustment=max_adj, climb_rate=1.0, digits=0)
    max_spin.connect("value-changed", lambda spin: config.set_property("max_side", spin.get_value_as_int()))
    grid.attach(max_label, 0, row, 1, 1)
    grid.attach(max_spin, 1, row, 1, 1)
    row += 1

    shift_label = Gtk.Label.new_with_mnemonic(_("_Parallax (px):"))
    shift_label.set_halign(Gtk.Align.START)
    shift_adj = Gtk.Adjustment.new(24, 0, 512, 1, 8, 0)
    shift_spin = Gtk.SpinButton(adjustment=shift_adj, climb_rate=1.0, digits=0)
    shift_spin.connect("value-changed", lambda spin: config.set_property("max_shift", spin.get_value_as_int()))
    grid.attach(shift_label, 0, row, 1, 1)
    grid.attach(shift_spin, 1, row, 1, 1)
    row += 1

    output_label = Gtk.Label.new_with_mnemonic(_("_Create:"))
    output_label.set_halign(Gtk.Align.START)
    output_combo = Gtk.ComboBoxText()
    output_combo.append("side_by_side", _("Side-by-side (new tab)"))
    output_combo.append("anaglyph", _("Red-cyan anaglyph (new tab)"))
    output_combo.append("both", _("Both (new tabs)"))
    output_combo.connect("changed", lambda cb: config.set_property("stereo_output", cb.get_active_id() or "side_by_side"))
    grid.attach(output_label, 0, row, 1, 1)
    grid.attach(output_combo, 1, row, 1, 1)

    variant_combo.set_active_id(saved.get("variant") or "vits")
    download_check.set_active(bool(saved.get("download_if_missing")))
    max_spin.set_value(int(saved.get("max_side") or 1024))
    shift_spin.set_value(int(saved.get("stereo_max_shift") or 24))
    output_combo.set_active_id(saved.get("stereo_output") or "side_by_side")

    config.set_property("variant", variant_combo.get_active_id() or "vits")
    config.set_property("download_if_missing", download_check.get_active())
    config.set_property("max_side", max_spin.get_value_as_int())
    config.set_property("max_shift", shift_spin.get_value_as_int())
    config.set_property("stereo_output", output_combo.get_active_id() or "side_by_side")

    uihelpers.wire_text_dialog(dialog, [], [variant_combo, download_check, max_spin, shift_spin, output_combo])
    dialog.show_all()
    variant_combo.grab_focus()
    response = dialog.run()
    dialog.destroy()
    display = Gdk.Display.get_default()
    if display is not None:
        display.flush()
    if response != Gtk.ResponseType.OK:
        return False

    persist = load_saved()
    persist.update({
        "variant": config.get_property("variant"),
        "download_if_missing": bool(config.get_property("download_if_missing")),
        "max_side": int(config.get_property("max_side")),
        "stereo_max_shift": int(config.get_property("max_shift")),
        "stereo_output": config.get_property("stereo_output"),
    })
    save_config(persist)
    return True

def stereo_func(procedure, run_mode, image, drawables, config, data):
    if run_mode == Gimp.RunMode.INTERACTIVE:
        GimpUi.init(PLUGIN_NAME)
        if not stereo_dialog(config):
            return procedure.new_return_values(Gimp.PDBStatusType.CANCEL, GLib.Error())

    if not drawables:
        return procedure.new_return_values(Gimp.PDBStatusType.EXECUTION_ERROR, GLib.Error(_("No drawable provided.")))

    Gimp.context_push()
    temp_dir = Path(tempfile.gettempdir())
    input_path = temp_dir / f"gimp_depthmap_input_{os.getpid()}.png"
    sbs_path = temp_dir / f"gimp_depthmap_sbs_{os.getpid()}.png"
    anag_path = temp_dir / f"gimp_depthmap_anaglyph_{os.getpid()}.png"

    try:
        Gimp.progress_init(_("Saving layer for stereo rendering..."))
        export_layer_png(image, drawables[0], input_path)

        output_mode = config.get_property("stereo_output")
        Gimp.progress_set_text(_("Rendering stereo views..."))
        Gimp.progress_pulse()

        _run_worker({
            "mode": "stereo",
            "input_path": str(input_path),
            "variant": config.get_property("variant"),
            "download_if_missing": bool(config.get_property("download_if_missing")),
            "max_side": int(config.get_property("max_side")),
            "max_shift": int(config.get_property("max_shift")),
            "output_sbs": str(sbs_path) if output_mode in ("side_by_side", "both") else None,
            "output_anaglyph": str(anag_path) if output_mode in ("anaglyph", "both") else None,
        })

        for path, layer_name in ((sbs_path, _("Stereo (left | right)")), (anag_path, _("Anaglyph"))):
            if path.exists():
                new_image = Gimp.file_load(Gimp.RunMode.NONINTERACTIVE, Gio.File.new_for_path(str(path)))
                if new_image:
                    layers = new_image.get_layers()
                    if layers:
                        layers[0].set_name(layer_name)
                    Gimp.Display.new(new_image)
    except Exception as e:
        Gimp.message(_("An unexpected error occurred: %s") % e)
        return procedure.new_return_values(Gimp.PDBStatusType.EXECUTION_ERROR, GLib.Error(str(e)))
    finally:
        for p in (input_path, sbs_path, anag_path):
            if p.exists():
                os.remove(p)
        Gimp.context_pop()

    return procedure.new_return_values(Gimp.PDBStatusType.SUCCESS, GLib.Error())

def create_stereo_procedure(plugin, name):
    procedure = Gimp.ImageProcedure.new(plugin, name, Gimp.PDBProcType.PLUGIN, stereo_func, None)
    procedure.set_image_types("RGB*, GRAY*")
    procedure.set_sensitivity_mask(Gimp.ProcedureSensitivityMask.DRAWABLE | Gimp.ProcedureSensitivityMask.DRAWABLES)
    procedure.set_documentation(_("Stereo Views"), _("Renders left and right eye views of the scene."), name)
    procedure.set_menu_label(_("Stereo _Views..."))
    procedure.set_attribution("Hugging Face (Depth Anything V2)", "Plugin Author", "2026")
    procedure.add_menu_path("<Image>/Filters/AI/")

    variant_choice = Gimp.Choice.new()
    for i, key in enumerate(MODEL_CONFIGS):
        variant_choice.add(key, i, key, VARIANT_LABELS[key])
    procedure.add_choice_argument("variant", _("Depth Anything V2 _Variant"), _("Depth Anything V2 model size"), variant_choice, "vits", GObject.ParamFlags.READWRITE)
    procedure.add_boolean_argument("download_if_missing", _("_Download if missing"), _("Fetch checkpoint if missing"), True, GObject.ParamFlags.READWRITE)
    procedure.add_int_argument("max_side", _("_Max side (px)"), _("Larger side of inference resolution"), 256, 4096, 1024, GObject.ParamFlags.READWRITE)
    procedure.add_int_argument("max_shift", _("_Parallax (px)"), _("Maximum horizontal shift between eyes"), 0, 512, 24, GObject.ParamFlags.READWRITE)

    output_choice = Gimp.Choice.new()
    output_choice.add("side_by_side", 0, "side_by_side", _("Side-by-side (new tab)"))
    output_choice.add("anaglyph", 1, "anaglyph", _("Red-cyan anaglyph (new tab)"))
    output_choice.add("both", 2, "both", _("Both (new tabs)"))
    procedure.add_choice_argument("stereo_output", _("_Create"), _("Which combined result to open"), output_choice, "side_by_side", GObject.ParamFlags.READWRITE)
    return procedure

class DepthMap(Gimp.PlugIn):
    __gtype_name__ = "DepthMap"

    def do_set_i18n(self, procname):
        return True, PLUGIN_NAME, None

    def do_query_procedures(self):
        return ['python-fu-depthmap', 'python-fu-depthmap-stereo']

    def do_create_procedure(self, name):
        Gegl.init(None)
        if name == 'python-fu-depthmap-stereo':
            return create_stereo_procedure(self, name)
        procedure = Gimp.ImageProcedure.new(self, name, Gimp.PDBProcType.PLUGIN, depthmap_func, None)
        procedure.set_image_types("RGB*, GRAY*")
        procedure.set_sensitivity_mask(Gimp.ProcedureSensitivityMask.DRAWABLE | Gimp.ProcedureSensitivityMask.DRAWABLES)
        procedure.set_documentation(_("Depth Map"), _("Creates a depth map layer from the active layer."), name)
        procedure.set_menu_label(_("_Depth Map..."))
        procedure.set_attribution("Hugging Face (Depth Anything V2)", "Plugin Author", "2026")
        procedure.add_menu_path("<Image>/Filters/AI/")

        variant_choice = Gimp.Choice.new()
        for i, key in enumerate(MODEL_CONFIGS):
            variant_choice.add(key, i, key, VARIANT_LABELS[key])
        procedure.add_choice_argument("variant", _("Depth Anything V2 _Variant"), _("Depth Anything V2 model size"), variant_choice, "vits", GObject.ParamFlags.READWRITE)
        procedure.add_boolean_argument("download_if_missing", _("_Download if missing"), _("Fetch checkpoint if missing"), True, GObject.ParamFlags.READWRITE)

        output_choice = Gimp.Choice.new()
        output_choice.add("grayscale", 0, "grayscale", _("Grayscale"))
        output_choice.add("colored", 1, "colored", _("Colored (inferno)"))
        output_choice.add("both", 2, "both", _("Both"))
        procedure.add_choice_argument("output", _("_Output"), _("Depth layer contents"), output_choice, "grayscale", GObject.ParamFlags.READWRITE)
        procedure.add_int_argument("max_side", _("_Max side (px)"), _("Larger side of inference resolution"), 256, 4096, 1024, GObject.ParamFlags.READWRITE)
        procedure.add_boolean_argument("invert", _("_Invert (for lens blur)"), _("Swap near and far"), False, GObject.ParamFlags.READWRITE)
        procedure.add_boolean_argument("export_3d", _("_Export as 3D photo (Facebook)"), _("Export 3D photo"), False, GObject.ParamFlags.READWRITE)
        procedure.add_string_argument("export_3d_path", _("_3D photo path"), _("Base path for 3D photo export"), "", GObject.ParamFlags.READWRITE)
        return procedure

Gimp.main(DepthMap.__gtype_name__, sys.argv)
