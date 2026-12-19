# Smart File Manager

A multi-threaded Python + PyQt5 desktop application for finding duplicate files, previewing them safely, and organizing messy folders into nested categories with one-click undo.

## Features
- **3-Stage Duplicate Scanner (`QThread`):** Groups by file size, checks 4 KB partial SHA-256 hashes, and verifies full SHA-256 hashes without freezing the UI.
- **Recoverable Space & Batch Rules:** Displays live recoverable space, group counts, and checked counts; supports **Keep Oldest** / **Keep Newest** auto-selection.
- **Safe Deletion:** Moves selected or checked duplicates to the OS **Recycle Bin / Trash** via `send2trash`.
- **Inline Preview & Clipboard:** Previews images and text/code files, opens media/PDFs externally, and copies file paths or SHA-256 hashes.
- **Filters & Exclusions:** Skip hidden/dot files and custom extensions (`.tmp`, `.part`, etc.), plus filter results live (`Ctrl+F`).
- **Smart Folder Organizer:** Sorts loose files into `Images`, `Videos`, `Audio`, `Documents/PDFs`, `Code`, etc., with dry-run previews and collision-safe renames.
- **Reversible Moves & Cleanup:** Saves JSON logs in `.smart_organizer_logs/` for **Undo Last Organize**, cleans empty subfolders, and exports reports to CSV/JSON.
- **App Polish:** Menu bar, keyboard shortcuts (`Ctrl+O`, `Ctrl+F`, `F5`, `F1`), progress bar, protected-folder guard, built-in Help dialog/tab, and persistent config (`~/.smart_file_manager_config.json`).

## Installation & Run
```bash
git clone [https://github.com/YOUR_USERNAME/smart-file-manager.git](https://github.com/YOUR_USERNAME/smart-file-manager.git)
cd smart-file-manager
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python dublicate.py
