import tkinter as tk
from tkinter import ttk, messagebox
import json
import os
import sys

def show_settings_window(config_dir="config"):
    settings_path = os.path.join(config_dir, "settings.json")
    
    # Load
    if os.path.exists(settings_path):
        with open(settings_path, "r", encoding="utf-8") as f:
            raw_text = f.read()
    else:
        raw_text = "{}"

    root = tk.Tk()
    root.title("Buddy Settings")
    root.geometry("600x400")
    root.configure(padx=10, pady=10)

    lbl = ttk.Label(root, text="Settings JSON Configuration:")
    lbl.pack(anchor="nw", pady=(0, 5))

    text_area = tk.Text(root, wrap="none", font=("Consolas", 10))
    text_area.insert("1.0", raw_text)
    text_area.pack(expand=True, fill="both")

    def save():
        content = text_area.get("1.0", "end-1c")
        try:
            parsed = json.loads(content)
            with open(settings_path, "w", encoding="utf-8") as f:
                json.dump(parsed, f, indent=2)
            messagebox.showinfo("Success", "Settings saved successfully!\nRestart Buddy for changes to take effect.")
            root.destroy()
        except Exception as exc:
            messagebox.showerror("Error", f"Invalid JSON:\n{exc}")

    btn_frame = ttk.Frame(root)
    btn_frame.pack(fill="x", pady=(10, 0))

    save_btn = ttk.Button(btn_frame, text="Save & Close", command=save)
    save_btn.pack(side="right")

    cancel_btn = ttk.Button(btn_frame, text="Cancel", command=root.destroy)
    cancel_btn.pack(side="right", padx=(0, 10))

    root.mainloop()

if __name__ == "__main__":
    show_settings_window()
