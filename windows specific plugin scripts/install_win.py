import os
import re
import sys
import shutil
import subprocess
from pathlib import Path

# ==============================================================================
# 1. Paths & Configuration
# ==============================================================================
APPDATA = Path(os.environ.get("APPDATA", ""))
LOCALAPPDATA = Path(os.environ.get("LOCALAPPDATA", ""))
PROGRAMFILES = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))

GIMP_CONFIG_DIR = APPDATA / "GIMP" / "3.2"
PLUGINS_DEST = GIMP_CONFIG_DIR / "plug-ins"
PLUGINRC_FILE = GIMP_CONFIG_DIR / "pluginrc"
VENV_DIR = LOCALAPPDATA / "gimp-ai-venv"
VENV_PYTHON = VENV_DIR / "Scripts" / "python.exe"
REPO_DIR = Path(__file__).resolve().parent

LIGHTWEIGHT_PLUGINS = ["sd-server"]
HEAVY_PLUGINS = ["depthmap", "upscale", "bgremove", "aiedit", "dibr"]

CUDA_INDEX_URL = "https://pytorch.org"
HEAVY_PACKAGES = [
    "numpy",
    "pillow",
    "opencv-python",
    "matplotlib",
    "numba",
    "image_gen_aux",
    "diffusers",
    "transformers",
    "accelerate",
    "spandrel",
]

UIHELPERS_CONTENT = '''import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gimp", "3.0")
gi.require_version("GimpUi", "3.0")
from gi.repository import Gtk, Gimp, GimpUi, GLib

def show_error(message, title="Plugin Error"):
    dialog = Gtk.MessageDialog(
        transient_for=None,
        flags=0,
        message_type=Gtk.MessageType.ERROR,
        buttons=Gtk.ButtonsType.OK,
        text=title,
    )
    dialog.format_secondary_text(str(message))
    dialog.run()
    dialog.destroy()

def show_info(message, title="Info"):
    dialog = Gtk.MessageDialog(
        transient_for=None,
        flags=0,
        message_type=Gtk.MessageType.INFO,
        buttons=Gtk.ButtonsType.OK,
        text=title,
    )
    dialog.format_secondary_text(str(message))
    dialog.run()
    dialog.destroy()
'''

# ==============================================================================
# 2. Locate or Install MSVC Python 3.12 & Create ML Venv
# ==============================================================================
def find_msvc_python312():
    """Find standard Windows CPython 3.12 (not MSYS2/MinGW)."""
    # Try Windows py launcher first
    try:
        res = subprocess.run(
            ["py", "-3.12", "-c", "import sys; print(sys.executable)"],
            capture_output=True, text=True, check=True
        )
        exe = Path(res.stdout.strip())
        if exe.exists() and "mingw" not in str(exe).lower():
            return exe
    except Exception:
        pass

    # Fallback common install paths
    candidates = [
        LOCALAPPDATA / "Programs" / "Python" / "Python312" / "python.exe",
        PROGRAMFILES / "Python312" / "python.exe",
        Path(r"C:\Python312\python.exe"),
    ]
    for path in candidates:
        if path.exists():
            return path
    return None

def ensure_msvc_python312():
    """Ensure standard MSVC Python 3.12 is installed on Windows."""
    py312 = find_msvc_python312()
    if py312:
        print(f"[+] Found MSVC Python 3.12: {py312}")
        return py312

    print("[*] Python 3.12 not found. Installing via winget...")
    try:
        subprocess.run(
            [
                "winget", "install", "-e", "--id", "Python.Python.3.12",
                "--scope", "user", "--accept-package-agreements", "--accept-source-agreements"
            ],
            check=True
        )
    except Exception as e:
        print(f"[!] Automatic winget install failed: {e}")
        print("    Please install Python 3.12 (64-bit Windows installer) from python.org and re-run.")
        sys.exit(1)

    py312 = find_msvc_python312()
    if not py312:
        print("[!] Python 3.12 installed, but could not locate python.exe. Restart terminal and re-run.")
        sys.exit(1)
    return py312

def setup_ml_venv(py312_exe):
    """Create %LOCALAPPDATA%\\gimp-ai-venv and install CUDA PyTorch + ML wheels."""
    if not VENV_PYTHON.exists():
        print(f"[*] Creating isolated ML virtual environment at: {VENV_DIR}")
        subprocess.run([str(py312_exe), "-m", "venv", str(VENV_DIR)], check=True)
    else:
        print(f"[+] Using existing ML virtual environment: {VENV_DIR}")

    print("[*] Upgrading pip in ML venv...")
    subprocess.run([str(VENV_PYTHON), "-m", "pip", "install", "--upgrade", "pip"], check=True)

    print("[*] Installing CUDA PyTorch (torch, torchvision) into ML venv...")
    subprocess.run([
        str(VENV_PYTHON), "-m", "pip", "install",
        "torch", "torchvision", "--index-url", CUDA_INDEX_URL
    ], check=True)

    print("[*] Installing ML dependencies (numpy, opencv, diffusers, spandrel, etc.)...")
    subprocess.run([
        str(VENV_PYTHON), "-m", "pip", "install", *HEAVY_PACKAGES
    ], check=True)

    # Handle depth-anything-v2 if bundled locally without setup.py/pyproject.toml
    depth_repo = REPO_DIR / "depthmap" / "depth_anything_v2"
    if depth_repo.exists():
        site_pkgs = VENV_DIR / "Lib" / "site-packages" / "depth_anything_v2"
        if site_pkgs.exists():
            shutil.rmtree(site_pkgs)
        shutil.copytree(depth_repo, site_pkgs)
        print("[+] Linked depth_anything_v2 package directly into ML venv site-packages.")

# ==============================================================================
# 3. GIMP MinGW Python Setup (UI + HTTP Only)
# ==============================================================================
def find_gimp_python():
    """Find GIMP 3.2's bundled MinGW python.exe."""
    candidates = [
        PROGRAMFILES / "GIMP 3" / "bin" / "python.exe",
        PROGRAMFILES / "GIMP 3.2" / "bin" / "python.exe",
        LOCALAPPDATA / "Programs" / "GIMP 3" / "bin" / "python.exe",
        LOCALAPPDATA / "Programs" / "GIMP 3.2" / "bin" / "python.exe",
    ]
    for path in candidates:
        if path.exists():
            return path
    return None

def install_gimp_ui_packages(gimp_python):
    """Install only pure-Python/MinGW-safe packages into GIMP's Python."""
    print(f"[*] Installing requests & pillow into GIMP Python: {gimp_python}")
    subprocess.run([
        str(gimp_python), "-m", "pip", "install",
        "--break-system-packages", "--upgrade", "requests", "pillow"
    ], check=True)

# ==============================================================================
# 4. Shared Helpers & Windows Subprocess Patching
# ==============================================================================
def ensure_shared_helpers():
    """Copy or generate uihelpers.py and hfhub.py in the root of GIMP's plug-ins folder."""
    PLUGINS_DEST.mkdir(parents=True, exist_ok=True)

    repo_uihelpers = REPO_DIR / "uihelpers.py"
    dest_uihelpers = PLUGINS_DEST / "uihelpers.py"
    if repo_uihelpers.exists():
        shutil.copy2(repo_uihelpers, dest_uihelpers)
        print("[+] Copied uihelpers.py to plug-ins root.")
    else:
        dest_uihelpers.write_text(UIHELPERS_CONTENT, encoding="utf-8")
        print("[+] Generated missing uihelpers.py in plug-ins root.")

    repo_hfhub = REPO_DIR / "hfhub.py"
    if repo_hfhub.exists():
        shutil.copy2(repo_hfhub, PLUGINS_DEST / "hfhub.py")
        print("[+] Copied hfhub.py to plug-ins root.")

    # Write a helper config module so patched plugins always know where VENV_PYTHON lives
    env_bridge = PLUGINS_DEST / "win_ml_env.py"
    env_bridge.write_text(
        f'VENV_PYTHON = r"{VENV_PYTHON}"\nVENV_DIR = r"{VENV_DIR}"\n',
        encoding="utf-8"
    )
    print("[+] Created win_ml_env.py bridge config in plug-ins root.")

def patch_python_file(py_path, is_heavy=False):
    """Patch Unix-only locale calls and redirect heavy ML subprocesses to Python 3.12 venv."""
    text = py_path.read_text(encoding="utf-8")
    original = text

    # 1. Fix Unix-only locale.bindtextdomain
    locale_pattern = re.compile(r"^([ \t]*)(locale\.bindtextdomain\([^\n]+\))", re.MULTILINE)
    text = locale_pattern.sub(r'\1if hasattr(locale, "bindtextdomain"): \2', text)

    # 2. For heavy plugins: ensure sys.executable subprocess calls use VENV_PYTHON instead of GIMP's MinGW python
    if is_heavy:
        if "import win_ml_env" not in text:
            text = "import win_ml_env\n" + text
        text = text.replace("sys.executable", "win_ml_env.VENV_PYTHON")

    if text != original:
        py_path.write_text(text, encoding="utf-8")
        print(f"    [~] Patched {py_path.name} (heavy_bridge={is_heavy})")

def install_plugin(plugin_name, is_heavy=False):
    """Copy plugin directory to GIMP plug-ins folder and apply Windows patches."""
    src = REPO_DIR / plugin_name
    dst = PLUGINS_DEST / plugin_name

    if not src.exists() or not src.is_dir():
        print(f"[-] Skipping '{plugin_name}' (folder not found in repo).")
        return

    if dst.exists():
        shutil.rmtree(dst)

    shutil.copytree(src, dst)
    print(f"[+] Copied plugin: {plugin_name}")

    for py_file in dst.rglob("*.py"):
        patch_python_file(py_file, is_heavy=is_heavy)

def clear_pluginrc():
    """Delete pluginrc so GIMP re-scans and registers all plugins on next launch."""
    if PLUGINRC_FILE.exists():
        PLUGINRC_FILE.unlink()
        print("[+] Cleared pluginrc cache.")

# ==============================================================================
# 5. Main Execution
# ==============================================================================
def main():
    print("=== GIMP 3.2 Full AI Plugins 1-Click Windows Installer ===\n")

    if not GIMP_CONFIG_DIR.exists():
        print(f"[!] GIMP 3.2 config folder not found at {GIMP_CONFIG_DIR}.")
        print("    Please launch GIMP 3.2 once first so it creates your profile folder.")
        input("\nPress Enter to exit...")
        sys.exit(1)

    # Step 1: Build external MSVC Python 3.12 ML environment
    py312 = ensure_msvc_python312()
    setup_ml_venv(py312)

    # Step 2: Configure GIMP's internal MinGW Python (UI + HTTP only)
    gimp_py = find_gimp_python()
    if gimp_py:
        install_gimp_ui_packages(gimp_py)
    else:
        print("[!] Warning: Could not auto-detect GIMP 3.2 python.exe.")

    # Step 3: Copy shared helpers & bridge config
    ensure_shared_helpers()

    # Step 4: Install lightweight plugins (sd-server)
    print("\n[*] Installing lightweight API plugins...")
    for plugin in LIGHTWEIGHT_PLUGINS:
        install_plugin(plugin, is_heavy=False)

    # Step 5: Install & bridge heavy ML plugins (depthmap, upscale, etc.)
    print("\n[*] Installing & bridging heavy ML plugins to Python 3.12 venv...")
    for plugin in HEAVY_PLUGINS:
        install_plugin(plugin, is_heavy=True)

    # Step 6: Flush pluginrc
    print()
    clear_pluginrc()
    print("\n=== Installation Complete! Launch GIMP 3.2 to use all AI plugins. ===")
    input("Press Enter to exit...")

if __name__ == "__main__":
    main()
