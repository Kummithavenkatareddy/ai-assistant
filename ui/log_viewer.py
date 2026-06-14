import tkinter as tk
from tkinter import ttk
import os

def show_log_viewer(log_file="logs/buddy.log"):
    root = tk.Tk()
    root.title("Buddy Logs")
    root.geometry("800x600")
    
    text_area = tk.Text(root, wrap="none", font=("Consolas", 9), bg="#1e1e1e", fg="#cccccc")
    text_area.pack(expand=True, fill="both")
    
    scrollbar_y = ttk.Scrollbar(text_area, orient="vertical", command=text_area.yview)
    scrollbar_y.pack(side="right", fill="y")
    text_area.configure(yscrollcommand=scrollbar_y.set)
    
    scrollbar_x = ttk.Scrollbar(text_area, orient="horizontal", command=text_area.xview)
    scrollbar_x.pack(side="bottom", fill="x")
    text_area.configure(xscrollcommand=scrollbar_x.set)

    def update_logs():
        if os.path.exists(log_file):
            try:
                with open(log_file, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()
                
                # Only update if changed (simple length check)
                current_len = len(text_area.get("1.0", "end-1c"))
                if len(content) != current_len:
                    # Save scroll position
                    at_bottom = text_area.yview()[1] == 1.0
                    
                    text_area.config(state="normal")
                    text_area.delete("1.0", "end")
                    text_area.insert("1.0", content)
                    text_area.config(state="disabled")
                    
                    if at_bottom:
                        text_area.yview_moveto(1.0)
            except Exception:
                pass
        
        # Poll every 1000ms
        root.after(1000, update_logs)

    update_logs()
    root.mainloop()

if __name__ == "__main__":
    show_log_viewer()
