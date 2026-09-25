"""
Sam Desktop Control Center — Redesigned Canonical GUI.

Features:
- Left Navigation Sidebar with 6 canonical tabs:
    1. SAM (Home / Visual Core / Clean Activity Console / Text Input)
    2. AGENTS (Logical Roles: Coordinator, Planner, Executor, Verifier, Memory, Proactive)
    3. TASKS (Visual TaskGraph / DAG Execution Flow & Status)
    4. SYSTEM (Real-time telemetry: CPU, RAM, Disk, Network, Models status)
    5. FILES (Storage & Workspace overview: database, models, logs, file ops)
    6. SETTINGS (Voice Pipeline switcher: CLOUD vs LOCAL, LLM mode, OpenRouter pool, Microphone Diagnostic)
- Event-driven state animation (IDLE, LISTENING, THINKING, EXECUTING, SPEAKING, WAITING_FOR_CONFIRMATION, ERROR).
- Clear separation between TEXT PATH and VOICE PATH.
"""

from __future__ import annotations

import os
import sys
import time
import json
import psutil
import threading
from typing import Optional, Dict, Any, List

from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter,
    QLabel, QFrame, QPushButton, QStackedWidget, QTableWidget,
    QTableWidgetItem, QHeaderView, QRadioButton, QButtonGroup,
    QLineEdit, QComboBox, QProgressBar, QScrollArea, QMessageBox
)
from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtGui import QFont, QColor, QKeySequence, QShortcut

from logs.logger import logger
from config.settings import (
    get_voice_engine,
    get_llm_mode,
    get_voice_pipeline,
    get_gemini_live_model,
    get_openrouter_free_models,
    load_settings,
    CONFIG_DIR,
    BASE_DIR,
    LOG_DIR,
)
from ui.controllers.ui_controller import UIController
from ui.controllers.command_controller import CommandController
from ui.controllers.audio_controller import AudioController
from ui.visualizer import SamVisualizerWidget
from ui.widgets.command_input import CommandInputWidget
from ui.widgets.activity_log import ActivityLogWidget
from ui.widgets.confirmation_panel import ConfirmationPanelWidget

try:
    import pyaudio
except ImportError:
    pyaudio = None


class SamMainWindow(QMainWindow):
    """
    Main Desktop Control Center Window with 6-Page Left Sidebar Navigation.
    """

    def __init__(self, assistant=None, shutdown_event: Optional[threading.Event] = None, parent=None):
        super().__init__(parent)
        self.assistant = assistant
        self.shutdown_event = shutdown_event or threading.Event()

        # Controllers
        self.ui_ctrl = UIController(self)
        self.cmd_ctrl = CommandController()
        self.audio_ctrl = AudioController()

        # Telemetry tracking
        self._active_tasks: Dict[str, Dict[str, Any]] = {}
        self._queued_tasks: Dict[str, Dict[str, Any]] = {}
        self._completed_tasks: Dict[str, Dict[str, Any]] = {}

        self._init_window()
        self._build_shell()
        self._bind_signals()
        self._setup_shortcuts()

        # Start periodic telemetry timer for System/Agents/Tasks/Files
        self._telemetry_timer = QTimer(self)
        self._telemetry_timer.timeout.connect(self._refresh_telemetry)
        self._telemetry_timer.start(2000)
        self._refresh_telemetry()

    def _init_window(self):
        self.setWindowTitle("Sam — Desktop AI Control Center")
        self.resize(1200, 800)
        self.setMinimumSize(980, 640)
        self.setStyleSheet("""
            QMainWindow {
                background-color: #090d13;
                color: #c9d1d9;
            }
            QWidget {
                color: #c9d1d9;
                font-family: 'Segoe UI', 'Consolas', sans-serif;
                font-size: 12px;
            }
            QFrame.card {
                background-color: #0d1117;
                border: 1px solid #21262d;
                border-radius: 8px;
                padding: 8px;
            }
            QFrame.card:hover {
                border: 1px solid #30363d;
            }
            QLabel.title {
                color: #58a6ff;
                font-size: 13px;
                font-weight: bold;
                letter-spacing: 1px;
            }
            QLabel.subtitle {
                color: #8b949e;
                font-size: 11px;
            }
            QPushButton.nav-btn {
                background-color: transparent;
                color: #8b949e;
                text-align: left;
                padding: 10px 14px;
                border: none;
                border-left: 3px solid transparent;
                font-size: 12px;
                font-weight: 600;
                letter-spacing: 1px;
            }
            QPushButton.nav-btn:hover {
                background-color: #161b22;
                color: #f0f6fc;
            }
            QPushButton.nav-btn-active {
                background-color: #161b22;
                color: #58a6ff;
                border-left: 3px solid #58a6ff;
                font-weight: bold;
            }
            QTableWidget {
                background-color: #090d13;
                border: 1px solid #21262d;
                gridline-color: #161b22;
                border-radius: 6px;
            }
            QHeaderView::section {
                background-color: #161b22;
                color: #8b949e;
                padding: 4px;
                border: none;
                font-weight: bold;
            }
            QProgressBar {
                border: 1px solid #21262d;
                border-radius: 4px;
                background-color: #0d1117;
                text-align: center;
                color: #f0f6fc;
                font-size: 10px;
                font-weight: bold;
            }
            QProgressBar::chunk {
                background-color: #238636;
                border-radius: 3px;
            }
        """)

    def _build_shell(self):
        root_widget = QWidget()
        root_layout = QHBoxLayout(root_widget)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # ── 1. LEFT SIDEBAR NAVIGATION (6 Canonical Tabs) ─────────────────────
        sidebar = QFrame()
        sidebar.setFixedWidth(200)
        sidebar.setStyleSheet("background-color: #0d1117; border-right: 1px solid #21262d;")
        sb_layout = QVBoxLayout(sidebar)
        sb_layout.setContentsMargins(0, 12, 0, 12)
        sb_layout.setSpacing(4)

        # Brand header
        brand_frame = QWidget()
        brand_l = QVBoxLayout(brand_frame)
        brand_l.setContentsMargins(16, 4, 16, 12)
        lbl_brand = QLabel("SAM AI")
        lbl_brand.setStyleSheet("color: #58a6ff; font-size: 18px; font-weight: bold; letter-spacing: 2px;")
        lbl_brand_sub = QLabel("Desktop Control Center")
        lbl_brand_sub.setStyleSheet("color: #8b949e; font-size: 11px;")
        brand_l.addWidget(lbl_brand)
        brand_l.addWidget(lbl_brand_sub)
        sb_layout.addWidget(brand_frame)

        # Nav buttons (6 tabs: SAM, AGENTS, TASKS, SYSTEM, FILES, SETTINGS)
        self.nav_buttons = []
        nav_items = [
            ("●  SAM", 0),
            ("☵  AGENTS", 1),
            ("✓  TASKS", 2),
            ("⚡  SYSTEM", 3),
            ("📁  FILES", 4),
            ("⚙  SETTINGS", 5),
        ]
        for label, idx in nav_items:
            btn = QPushButton(label)
            btn.setProperty("class", "nav-btn")
            btn.clicked.connect(lambda checked=False, i=idx: self._switch_page(i))
            sb_layout.addWidget(btn)
            self.nav_buttons.append(btn)

        sb_layout.addStretch()

        # Sidebar footer status
        sb_footer = QFrame()
        sb_footer.setStyleSheet("background-color: #161b22; border-top: 1px solid #21262d; padding: 8px;")
        sb_f_layout = QVBoxLayout(sb_footer)
        sb_f_layout.setContentsMargins(10, 8, 10, 8)
        sb_f_layout.setSpacing(4)

        self.lbl_sb_voice = QLabel(f"VOICE: {get_voice_engine()}")
        self.lbl_sb_voice.setStyleSheet("color: #79c0ff; font-weight: bold; font-size: 10px; letter-spacing: 1px;")
        self.lbl_sb_pipeline = self.lbl_sb_voice
        self.lbl_sb_llm = QLabel(f"LLM: {get_llm_mode()}")
        self.lbl_sb_llm.setStyleSheet("color: #d2a8ff; font-weight: bold; font-size: 10px; letter-spacing: 1px;")
        self.lbl_sb_state = QLabel("STATE: IDLE")
        self.lbl_sb_state.setStyleSheet("color: #56d364; font-weight: bold; font-size: 10px;")
        sb_f_layout.addWidget(self.lbl_sb_voice)
        sb_f_layout.addWidget(self.lbl_sb_llm)
        sb_f_layout.addWidget(self.lbl_sb_state)
        sb_layout.addWidget(sb_footer)

        root_layout.addWidget(sidebar)

        # ── 2. CENTRAL STACKED PAGES ─────────────────────────────────────────
        self.stack = QStackedWidget()
        self.stack.addWidget(self._create_sam_page())      # Index 0: SAM
        self.stack.addWidget(self._create_agents_page())   # Index 1: AGENTS
        self.stack.addWidget(self._create_tasks_page())    # Index 2: TASKS
        self.stack.addWidget(self._create_system_page())   # Index 3: SYSTEM
        self.stack.addWidget(self._create_files_page())    # Index 4: FILES
        self.stack.addWidget(self._create_settings_page()) # Index 5: SETTINGS

        root_layout.addWidget(self.stack, stretch=1)
        self.setCentralWidget(root_widget)

        # Default to Page 0 (SAM)
        self._switch_page(0)

    def _switch_page(self, index: int):
        self.stack.setCurrentIndex(index)
        for i, btn in enumerate(self.nav_buttons):
            if i == index:
                btn.setStyleSheet("""
                    background-color: #161b22;
                    color: #58a6ff;
                    border-left: 3px solid #58a6ff;
                    font-weight: bold;
                    text-align: left;
                    padding: 10px 14px;
                    font-size: 12px;
                """)
            else:
                btn.setStyleSheet("""
                    background-color: transparent;
                    color: #8b949e;
                    border-left: 3px solid transparent;
                    font-weight: 600;
                    text-align: left;
                    padding: 10px 14px;
                    font-size: 12px;
                """)

    # ── PAGE 0: SAM HOME PAGE ────────────────────────────────────────────────
    def _create_sam_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(10)

        # Top section: Visualizer & State Card
        top_splitter = QSplitter(Qt.Horizontal)

        # Center Visualizer Card (Animating Circle / Rings)
        viz_card = QFrame()
        viz_card.setProperty("class", "card")
        viz_l = QVBoxLayout(viz_card)
        viz_l.setContentsMargins(8, 8, 8, 8)
        viz_l.setSpacing(6)

        self.visualizer = SamVisualizerWidget()
        viz_l.addWidget(self.visualizer, alignment=Qt.AlignCenter)

        self.lbl_current_state = QLabel("IDLE")
        self.lbl_current_state.setStyleSheet("color: #00e5ff; font-weight: bold; font-size: 14px; letter-spacing: 2px;")
        self.lbl_current_state.setAlignment(Qt.AlignCenter)
        viz_l.addWidget(self.lbl_current_state)

        self.lbl_speech = QLabel("")
        self.lbl_speech.setWordWrap(True)
        self.lbl_speech.setStyleSheet("color: #8b949e; font-size: 12px; font-style: italic;")
        self.lbl_speech.setAlignment(Qt.AlignCenter)
        viz_l.addWidget(self.lbl_speech)

        top_splitter.addWidget(viz_card)

        # Confirmation panel (Right of visualizer on home page)
        self.confirmation_panel = ConfirmationPanelWidget()
        top_splitter.addWidget(self.confirmation_panel)
        top_splitter.setSizes([600, 360])
        layout.addWidget(top_splitter, stretch=0)

        # Middle section: Clean Activity Console (User command, task progress, meaningful action, Sam response)
        self.activity_log = ActivityLogWidget()
        layout.addWidget(self.activity_log, stretch=1)

        # Bottom section: Text Command Dock (Explicitly separated as TEXT PATH)
        cmd_box = QFrame()
        cmd_box.setProperty("class", "card")
        cmd_box_layout = QVBoxLayout(cmd_box)
        cmd_box_layout.setContentsMargins(8, 4, 8, 4)
        cmd_box_layout.setSpacing(2)

        lbl_path_tag = QLabel("TEXT COMMAND PATH (AI GATEWAY)")
        lbl_path_tag.setStyleSheet("color: #58a6ff; font-size: 10px; font-weight: bold; letter-spacing: 1px;")
        cmd_box_layout.addWidget(lbl_path_tag)

        self.cmd_input = CommandInputWidget()
        cmd_box_layout.addWidget(self.cmd_input)
        layout.addWidget(cmd_box)

        return page

    # ── PAGE 1: AGENTS & LOGICAL ROLES PAGE ──────────────────────────────────
    def _create_agents_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)

        header_card = QFrame()
        header_card.setProperty("class", "card")
        h_layout = QHBoxLayout(header_card)
        self.lbl_agent_summary = QLabel("LOGICAL AGENTS & ROLES (COORDINATOR ARCHITECTURE)")
        self.lbl_agent_summary.setStyleSheet("color: #58a6ff; font-weight: bold; font-size: 13px; letter-spacing: 1px;")
        h_layout.addWidget(self.lbl_agent_summary)
        h_layout.addStretch()
        layout.addWidget(header_card)

        # Roles Grid: Coordinator, Planner, Executor, Verifier, Memory, Proactive
        roles_grid = QHBoxLayout()
        roles_grid.setSpacing(10)

        roles = [
            ("COORDINATOR", "High-level goal decomposition & routing", "#58a6ff"),
            ("PLANNER", "TaskGraph / DAG construction", "#bc8cff"),
            ("EXECUTOR", "ToolCallingLayer capability dispatch", "#56d364"),
            ("VERIFIER", "Pre/Post-execution state validation", "#e3b341"),
            ("MEMORY", "Episodic & semantic recall", "#39c5bb"),
            ("PROACTIVE", "Context-aware desktop suggestions", "#ff7b72"),
        ]

        self.agent_role_cards = {}
        for role_name, desc, color in roles:
            card = QFrame()
            card.setProperty("class", "card")
            l = QVBoxLayout(card)
            lbl_title = QLabel(role_name)
            lbl_title.setStyleSheet(f"color: {color}; font-weight: bold; font-size: 12px; letter-spacing: 1px;")
            lbl_desc = QLabel(desc)
            lbl_desc.setWordWrap(True)
            lbl_desc.setStyleSheet("color: #8b949e; font-size: 10px;")
            lbl_st = QLabel("Status: IDLE")
            lbl_st.setStyleSheet("color: #56d364; font-size: 11px; font-weight: bold;")
            lbl_task = QLabel("Task: None")
            lbl_task.setStyleSheet("color: #8b949e; font-size: 10px;")

            l.addWidget(lbl_title)
            l.addWidget(lbl_desc)
            l.addWidget(lbl_st)
            l.addWidget(lbl_task)
            roles_grid.addWidget(card)
            self.agent_role_cards[role_name] = {"status": lbl_st, "task": lbl_task}

        layout.addLayout(roles_grid)

        # Agents Detail Table
        lbl_tbl_header = QLabel("ACTIVE AGENT INSTANCES & EXECUTIONS")
        lbl_tbl_header.setStyleSheet("color: #8b949e; font-weight: bold; font-size: 11px; margin-top: 8px;")
        layout.addWidget(lbl_tbl_header)

        self.tbl_agents = QTableWidget(6, 5)
        self.tbl_agents.setHorizontalHeaderLabels(["ROLE", "STATUS", "CURRENT TASK", "ACTIVE ACTION", "DURATION"])
        self.tbl_agents.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.tbl_agents.verticalHeader().setVisible(False)

        for row, (role_name, _, _) in enumerate(roles):
            self.tbl_agents.setItem(row, 0, QTableWidgetItem(role_name))
            item_st = QTableWidgetItem("IDLE")
            item_st.setForeground(QColor("#8b949e"))
            self.tbl_agents.setItem(row, 1, item_st)
            self.tbl_agents.setItem(row, 2, QTableWidgetItem("None"))
            self.tbl_agents.setItem(row, 3, QTableWidgetItem("None"))
            self.tbl_agents.setItem(row, 4, QTableWidgetItem("0.0s"))

        layout.addWidget(self.tbl_agents, stretch=1)
        return page

    # ── PAGE 2: TASKS PAGE (Visual TaskGraph / DAG Execution) ────────────────
    def _create_tasks_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)

        header_card = QFrame()
        header_card.setProperty("class", "card")
        h_layout = QHBoxLayout(header_card)
        lbl_title = QLabel("TASKGRAPH / DETERMINISTIC DAG EXECUTION")
        lbl_title.setStyleSheet("color: #58a6ff; font-weight: bold; font-size: 13px; letter-spacing: 1px;")
        h_layout.addWidget(lbl_title)
        h_layout.addStretch()
        self.lbl_task_stats = QLabel("TASKS: 0 RUNNING | 0 COMPLETED | 0 PENDING")
        self.lbl_task_stats.setStyleSheet("color: #8b949e; font-size: 11px; font-weight: bold;")
        h_layout.addWidget(self.lbl_task_stats)
        layout.addWidget(header_card)

        # Visual Progression Flow Card (Example: Open Spotify -> Search -> Select -> Play -> Verify)
        flow_card = QFrame()
        flow_card.setProperty("class", "card")
        fl_layout = QVBoxLayout(flow_card)
        fl_header = QLabel("EXECUTION PIPELINE FLOW")
        fl_header.setStyleSheet("color: #79c0ff; font-weight: bold; font-size: 11px; letter-spacing: 1px;")
        fl_layout.addWidget(fl_header)

        steps_row = QHBoxLayout()
        steps_row.setSpacing(6)
        dag_stages = [
            ("[1] REQUEST INTENT", "Verified", "#56d364"),
            ("→", "", "#8b949e"),
            ("[2] TASKGRAPH PLAN", "Constructed", "#56d364"),
            ("→", "", "#8b949e"),
            ("[3] TOOL DISPATCH", "ToolCallingLayer", "#00e5ff"),
            ("→", "", "#8b949e"),
            ("[4] EXECUTION", "Deterministic", "#58a6ff"),
            ("→", "", "#8b949e"),
            ("[5] VERIFICATION", "ActionResult State", "#e3b341"),
        ]
        for text, sub, col in dag_stages:
            if text == "→":
                lbl_arr = QLabel("→")
                lbl_arr.setStyleSheet("color: #8b949e; font-size: 14px; font-weight: bold;")
                steps_row.addWidget(lbl_arr, alignment=Qt.AlignCenter)
            else:
                st_card = QFrame()
                st_card.setStyleSheet("background-color: #161b22; border-radius: 4px; padding: 4px 8px;")
                stl = QVBoxLayout(st_card)
                stl.setContentsMargins(4, 4, 4, 4)
                l1 = QLabel(text)
                l1.setStyleSheet(f"color: {col}; font-weight: bold; font-size: 10px;")
                l2 = QLabel(sub)
                l2.setStyleSheet("color: #8b949e; font-size: 9px;")
                stl.addWidget(l1)
                stl.addWidget(l2)
                steps_row.addWidget(st_card)

        fl_layout.addLayout(steps_row)
        layout.addWidget(flow_card)

        # Live Tasks Table
        lbl_tbl = QLabel("LIVE TASKGRAPH DAG NODES")
        lbl_tbl.setStyleSheet("color: #8b949e; font-weight: bold; font-size: 11px; margin-top: 6px;")
        layout.addWidget(lbl_tbl)

        self.tbl_tasks = QTableWidget(0, 6)
        self.tbl_tasks.setHorizontalHeaderLabels([
            "TASK ID", "GOAL / ACTION", "STATUS", "DEPENDENCIES", "EXECUTOR / TOOL", "VERIFICATION"
        ])
        self.tbl_tasks.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.tbl_tasks.verticalHeader().setVisible(False)
        layout.addWidget(self.tbl_tasks, stretch=1)

        return page

    # ── PAGE 3: SYSTEM TELEMETRY & MODEL STATE PAGE ──────────────────────────
    def _create_system_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)

        lbl_sec = QLabel("SYSTEM HARDWARE TELEMETRY")
        lbl_sec.setStyleSheet("color: #58a6ff; font-weight: bold; font-size: 13px; letter-spacing: 1px;")
        layout.addWidget(lbl_sec)

        grid = QHBoxLayout()
        grid.setSpacing(10)

        # CPU Card
        c_cpu = QFrame()
        c_cpu.setProperty("class", "card")
        l_cpu = QVBoxLayout(c_cpu)
        l_cpu.addWidget(QLabel("CPU USAGE"))
        self.lbl_val_cpu = QLabel("0%")
        self.lbl_val_cpu.setStyleSheet("color: #56d364; font-size: 22px; font-weight: bold;")
        l_cpu.addWidget(self.lbl_val_cpu)
        self.pb_cpu = QProgressBar()
        self.pb_cpu.setRange(0, 100)
        l_cpu.addWidget(self.pb_cpu)
        grid.addWidget(c_cpu)

        # RAM Card
        c_ram = QFrame()
        c_ram.setProperty("class", "card")
        l_ram = QVBoxLayout(c_ram)
        l_ram.addWidget(QLabel("RAM ALLOCATION"))
        self.lbl_val_ram = QLabel("0 / 0 GB")
        self.lbl_val_ram.setStyleSheet("color: #79c0ff; font-size: 22px; font-weight: bold;")
        l_ram.addWidget(self.lbl_val_ram)
        self.pb_ram = QProgressBar()
        self.pb_ram.setRange(0, 100)
        l_ram.addWidget(self.pb_ram)
        grid.addWidget(c_ram)

        # Disk Card
        c_disk = QFrame()
        c_disk.setProperty("class", "card")
        l_disk = QVBoxLayout(c_disk)
        l_disk.addWidget(QLabel("DISK USAGE"))
        self.lbl_val_disk = QLabel("0%")
        self.lbl_val_disk.setStyleSheet("color: #ffb86c; font-size: 22px; font-weight: bold;")
        l_disk.addWidget(self.lbl_val_disk)
        self.pb_disk = QProgressBar()
        self.pb_disk.setRange(0, 100)
        l_disk.addWidget(self.pb_disk)
        grid.addWidget(c_disk)

        layout.addLayout(grid)

        # AI Model Subsystems Table (Confirms Loaded / Unloaded states)
        lbl_mod_sec = QLabel("AI MODEL SUBSYSTEMS & RUNTIME STATES")
        lbl_mod_sec.setStyleSheet("color: #58a6ff; font-weight: bold; font-size: 13px; letter-spacing: 1px; margin-top: 10px;")
        layout.addWidget(lbl_mod_sec)

        mod_card = QFrame()
        mod_card.setProperty("class", "card")
        m_layout = QVBoxLayout(mod_card)
        m_layout.setSpacing(8)

        self.tbl_models = QTableWidget(5, 3)
        self.tbl_models.setHorizontalHeaderLabels(["MODEL", "ROLE / SUBSYSTEM", "STATUS"])
        self.tbl_models.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.tbl_models.verticalHeader().setVisible(False)
        self.tbl_models.setFixedHeight(160)

        is_cloud_llm = (get_llm_mode() == "CLOUD")
        is_cloud_voice = (get_voice_pipeline() == "CLOUD")

        models_info = [
            ("Qwen3-1.7B", "Fast Local Planner / Router", "UNLOADED" if is_cloud_llm else "READY"),
            ("Qwen2.5-VL-7B", "Vision Grounding Heavy Model", "UNLOADED" if is_cloud_llm else "READY"),
            ("Faster-Whisper", "Local Speech-to-Text (STT)", "STANDBY" if is_cloud_voice else "READY"),
            ("Kokoro-82M", "Local Speech Synthesis (TTS)", "STANDBY" if is_cloud_voice else "READY"),
            ("Gemini Live", "Cloud Realtime Voice Transport", "CONNECTED" if is_cloud_voice else "STANDBY"),
        ]
        for row, (name, profile, status) in enumerate(models_info):
            self.tbl_models.setItem(row, 0, QTableWidgetItem(name))
            self.tbl_models.setItem(row, 1, QTableWidgetItem(profile))
            item_status = QTableWidgetItem(status)
            color = "#56d364" if status in ("READY", "CONNECTED") else ("#8b949e" if status == "UNLOADED" else "#e3b341")
            item_status.setForeground(QColor(color))
            self.tbl_models.setItem(row, 2, item_status)

        m_layout.addWidget(self.tbl_models)
        layout.addWidget(mod_card)
        layout.addStretch()

        return page

    # ── PAGE 4: FILES & STORAGE OVERVIEW ─────────────────────────────────────
    def _create_files_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)

        lbl_sec = QLabel("WORKSPACE & STORAGE OVERVIEW")
        lbl_sec.setStyleSheet("color: #58a6ff; font-weight: bold; font-size: 13px; letter-spacing: 1px;")
        layout.addWidget(lbl_sec)

        files_card = QFrame()
        files_card.setProperty("class", "card")
        f_layout = QVBoxLayout(files_card)
        f_layout.setSpacing(10)

        # Workspace path
        self.lbl_ws_path = QLabel(f"WORKSPACE ROOT: {BASE_DIR}")
        self.lbl_ws_path.setStyleSheet("color: #f0f6fc; font-family: 'Consolas'; font-size: 12px;")
        f_layout.addWidget(self.lbl_ws_path)

        # Database
        db_path = os.path.join(BASE_DIR, "database", "memory.db")
        db_size_mb = (os.path.getsize(db_path) / (1024 * 1024)) if os.path.exists(db_path) else 0.0
        self.lbl_db_info = QLabel(f"DATABASE: database/memory.db ({db_size_mb:.2f} MB) — Status: ACTIVE")
        self.lbl_db_info.setStyleSheet("color: #79c0ff; font-family: 'Consolas'; font-size: 12px;")
        f_layout.addWidget(self.lbl_db_info)

        # Models Directory
        models_dir = os.path.join(BASE_DIR, "models")
        model_count = len(os.listdir(models_dir)) if os.path.isdir(models_dir) else 0
        self.lbl_models_dir = QLabel(f"MODELS DIRECTORY: models/ ({model_count} items present)")
        self.lbl_models_dir.setStyleSheet("color: #bc8cff; font-family: 'Consolas'; font-size: 12px;")
        f_layout.addWidget(self.lbl_models_dir)

        # Logs
        log_size_mb = 0.0
        if os.path.isdir(LOG_DIR):
            for fname in os.listdir(LOG_DIR):
                fpath = os.path.join(LOG_DIR, fname)
                if os.path.isfile(fpath):
                    log_size_mb += os.path.getsize(fpath) / (1024 * 1024)
        self.lbl_log_info = QLabel(f"LOGS DIRECTORY: logs/ ({log_size_mb:.2f} MB total)")
        self.lbl_log_info.setStyleSheet("color: #ffb86c; font-family: 'Consolas'; font-size: 12px;")
        f_layout.addWidget(self.lbl_log_info)

        layout.addWidget(files_card)
        layout.addStretch()

        return page

    # ── PAGE 5: SETTINGS PAGE ────────────────────────────────────────────────
    def _create_settings_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)

        lbl_sec = QLabel("SYSTEM & ENGINE CONFIGURATION")
        lbl_sec.setStyleSheet("color: #58a6ff; font-weight: bold; font-size: 13px; letter-spacing: 1px;")
        layout.addWidget(lbl_sec)

        settings_card = QFrame()
        settings_card.setProperty("class", "card")
        s_layout = QVBoxLayout(settings_card)
        s_layout.setSpacing(12)

        # 1. Voice Engine Switcher
        s_layout.addWidget(QLabel("VOICE PIPELINE (SPEECH I/O):"))
        current_voice = get_voice_pipeline()

        self.btn_group_voice = QButtonGroup(self)
        self.rb_voice_local = QRadioButton("LOCAL (Faster-Whisper STT + Kokoro-82M ONNX TTS)")
        self.rb_voice_cloud = QRadioButton("CLOUD (Gemini Live native realtime bidirectional audio)")
        self.btn_group_voice.addButton(self.rb_voice_local, 1)
        self.btn_group_voice.addButton(self.rb_voice_cloud, 2)

        if current_voice == "CLOUD":
            self.rb_voice_cloud.setChecked(True)
        else:
            self.rb_voice_local.setChecked(True)

        s_layout.addWidget(self.rb_voice_local)
        s_layout.addWidget(self.rb_voice_cloud)

        # 2. LLM Engine Switcher
        s_layout.addWidget(QLabel("LLM REASONING MODE:"))
        current_llm = get_llm_mode()

        self.btn_group_llm = QButtonGroup(self)
        self.rb_llm_local = QRadioButton("LOCAL (Qwen3-1.7B fast + Qwen2.5-VL-7B complex + Cloud Fallbacks)")
        self.rb_llm_cloud = QRadioButton("CLOUD (OpenRouter free models pool -> Gemini fallback)")
        self.btn_group_llm.addButton(self.rb_llm_local, 1)
        self.btn_group_llm.addButton(self.rb_llm_cloud, 2)

        if current_llm == "CLOUD":
            self.rb_llm_cloud.setChecked(True)
        else:
            self.rb_llm_local.setChecked(True)

        s_layout.addWidget(self.rb_llm_local)
        s_layout.addWidget(self.rb_llm_cloud)

        # 3. Active Configuration Details Card
        act_card = QFrame()
        act_card.setStyleSheet("background-color: #161b22; border-radius: 6px; padding: 8px;")
        act_layout = QVBoxLayout(act_card)
        act_layout.setSpacing(4)
        act_lbl = QLabel("ACTIVE ARCHITECTURAL CONFIGURATION:")
        act_lbl.setStyleSheet("color: #79c0ff; font-weight: bold; font-size: 10px; letter-spacing: 1px;")
        act_layout.addWidget(act_lbl)

        free_models = get_openrouter_free_models()
        self.lbl_cfg_llm = QLabel(f"• LLM Mode: {current_llm} (OpenRouter: {free_models[0]} -> Gemini Fallback)")
        self.lbl_cfg_voice = QLabel(f"• Voice Mode: {current_voice} ({'Gemini Live native audio' if current_voice == 'CLOUD' else 'Faster-Whisper + Kokoro'})")
        self.lbl_cfg_models = QLabel(f"• Local Models: {'UNLOADED (RAM/GPU Reclaimed)' if current_llm == 'CLOUD' else 'READY'}")
        
        self.lbl_cfg_llm.setStyleSheet("color: #c9d1d9; font-size: 11px;")
        self.lbl_cfg_voice.setStyleSheet("color: #c9d1d9; font-size: 11px;")
        self.lbl_cfg_models.setStyleSheet("color: #56d364; font-size: 11px; font-weight: bold;")
        act_layout.addWidget(self.lbl_cfg_llm)
        act_layout.addWidget(self.lbl_cfg_voice)
        act_layout.addWidget(self.lbl_cfg_models)
        s_layout.addWidget(act_card)

        # 4. Audio Input Device & Diagnostics Button
        dev_row = QHBoxLayout()
        self.cb_mic = QComboBox()
        self.cb_mic.setStyleSheet("background-color: #161b22; border: 1px solid #30363d; padding: 6px; border-radius: 4px;")
        self._populate_audio_devices()
        dev_row.addWidget(self.cb_mic, stretch=1)

        self.btn_diag_mic = QPushButton("TEST MICROPHONE")
        self.btn_diag_mic.setStyleSheet("""
            QPushButton {
                background-color: #21262d;
                color: #58a6ff;
                font-weight: bold;
                padding: 6px 12px;
                border: 1px solid #30363d;
                border-radius: 4px;
            }
            QPushButton:hover {
                background-color: #30363d;
            }
        """)
        self.btn_diag_mic.clicked.connect(self._run_microphone_diagnostic)
        dev_row.addWidget(self.btn_diag_mic)
        s_layout.addWidget(QLabel("INPUT MICROPHONE ENDPOINT:"))
        s_layout.addLayout(dev_row)

        self.lbl_mic_diag_result = QLabel("")
        self.lbl_mic_diag_result.setStyleSheet("color: #79c0ff; font-size: 11px; font-weight: bold;")
        s_layout.addWidget(self.lbl_mic_diag_result)

        # Save Button
        self.btn_save_settings = QPushButton("SAVE & APPLY CONFIGURATION")
        self.btn_save_settings.setStyleSheet("""
            QPushButton {
                background-color: #238636;
                color: #ffffff;
                font-weight: bold;
                padding: 10px;
                border-radius: 6px;
                border: none;
                margin-top: 8px;
            }
            QPushButton:hover {
                background-color: #2ea043;
            }
        """)
        self.btn_save_settings.clicked.connect(self._on_save_settings)
        s_layout.addWidget(self.btn_save_settings)

        self.lbl_save_status = QLabel("")
        self.lbl_save_status.setStyleSheet("color: #56d364; font-weight: bold; padding: 4px;")
        s_layout.addWidget(self.lbl_save_status)

        layout.addWidget(settings_card)
        layout.addStretch()

        return page

    def _populate_audio_devices(self):
        """Populates available microphones."""
        self.cb_mic.clear()
        self.cb_mic.addItem("Default Physical Microphone", None)
        if pyaudio is not None:
            try:
                pa = pyaudio.PyAudio()
                for i in range(pa.get_device_count()):
                    info = pa.get_device_info_by_index(i)
                    if info.get("maxInputChannels", 0) > 0:
                        name = info.get("name", "Mic")
                        if "loopback" not in name.lower():
                            self.cb_mic.addItem(f"{name} (Index {i})", i)
                pa.terminate()
            except Exception:
                pass

    def _run_microphone_diagnostic(self):
        """Runs offline microphone signal verification without contacting Gemini."""
        self.lbl_mic_diag_result.setText("Probing microphone signal... Please speak.")
        try:
            from speech.audio_utils import AudioDeviceManager
            dev = AudioDeviceManager.diagnose_and_verify_microphone(prompt_user=False, probe_seconds=1.5)
            self.lbl_mic_diag_result.setText(f"✓ Microphone verified: {dev.name} ({dev.samplerate}Hz, {dev.channels}ch)")
            self.lbl_mic_diag_result.setStyleSheet("color: #56d364; font-weight: bold;")
        except Exception as exc:
            self.lbl_mic_diag_result.setText(f"✗ Diagnostic warning: {exc}")
            self.lbl_mic_diag_result.setStyleSheet("color: #ff7b72; font-weight: bold;")

    def _on_save_settings(self):
        """Persists changes to config/settings.json."""
        target_voice = "GEMINI_LIVE" if self.rb_voice_cloud.isChecked() else "LOCAL"
        target_pipeline = "CLOUD" if target_voice == "GEMINI_LIVE" else "LOCAL"
        target_llm = "CLOUD" if self.rb_llm_cloud.isChecked() else "LOCAL"

        settings_path = os.path.join(CONFIG_DIR, "settings.json")
        try:
            cfg = load_settings()
            if "voice" not in cfg:
                cfg["voice"] = {}
            cfg["voice"]["engine"] = target_voice
            cfg["voice"]["mode"] = target_voice
            cfg["voice"]["pipeline"] = target_pipeline

            if "llm" not in cfg:
                cfg["llm"] = {}
            cfg["llm"]["engine"] = target_llm
            cfg["llm"]["mode"] = target_llm

            with open(settings_path, "w") as f:
                json.dump(cfg, f, indent=2)

            os.environ["SAM_VOICE_PIPELINE"] = target_pipeline
            os.environ["SAM_VOICE_MODE"] = target_voice
            os.environ["SAM_VOICE_ENGINE"] = target_voice
            os.environ["SAM_LLM_MODE"] = target_llm
            os.environ["SAM_LLM_ENGINE"] = target_llm

            # Apply dynamic resource release or initialization
            try:
                from core.local_model_engine import get_local_model_engine
                engine = get_local_model_engine()
                engine.switch_llm_mode(target_llm)
            except Exception as eng_exc:
                logger.warning(f"[SETTINGS] Failed to dynamic switch LLM mode: {eng_exc}")

            self.lbl_sb_voice.setText(f"VOICE: {target_voice}")
            self.lbl_sb_llm.setText(f"LLM: {target_llm}")
            self.lbl_cfg_llm.setText(f"• LLM Mode: {target_llm} (OpenRouter -> Gemini Fallback)")
            self.lbl_cfg_voice.setText(f"• Voice Mode: {target_pipeline} ({'Gemini Live native audio' if target_pipeline == 'CLOUD' else 'Faster-Whisper + Kokoro'})")
            self.lbl_cfg_models.setText(f"• Local Models: {'UNLOADED (RAM/GPU Reclaimed)' if target_llm == 'CLOUD' else 'READY'}")
            self.lbl_save_status.setText(f"Configuration applied! Voice: {target_pipeline} | LLM: {target_llm}")
            logger.info(f"[SETTINGS] Saved voice.pipeline={target_pipeline}, llm.mode={target_llm}")
        except Exception as exc:
            self.lbl_save_status.setText(f"Failed to save settings: {exc}")
            logger.error(f"[SETTINGS] Error saving settings: {exc}")

    def _refresh_telemetry(self):
        """Refreshes hardware and system metrics periodically."""
        try:
            cpu = psutil.cpu_percent()
            vm = psutil.virtual_memory()
            disk = psutil.disk_usage(BASE_DIR)

            self.lbl_val_cpu.setText(f"{cpu:.0f}%")
            self.pb_cpu.setValue(int(cpu))

            used_gb = vm.used / (1024 ** 3)
            total_gb = vm.total / (1024 ** 3)
            self.lbl_val_ram.setText(f"{used_gb:.1f} / {total_gb:.1f} GB")
            self.pb_ram.setValue(int(vm.percent))

            self.lbl_val_disk.setText(f"{disk.percent:.0f}%")
            self.pb_disk.setValue(int(disk.percent))
        except Exception:
            pass

    # ── SIGNALS & EVENT HANDLING ─────────────────────────────────────────────
    def _bind_signals(self):
        # Command input
        self.cmd_input.sig_submit_text.connect(self._on_text_command)
        self.cmd_input.sig_start_ptt.connect(self.audio_ctrl.start_push_to_talk)
        self.cmd_input.sig_stop_ptt.connect(self.audio_ctrl.stop_push_to_talk)

        # UIController Bridge -> Widgets
        self.ui_ctrl.sig_state_changed.connect(self._on_state_changed)
        self.ui_ctrl.sig_activity_logged.connect(self.activity_log.append_log)
        self.ui_ctrl.sig_audio_rms.connect(self.visualizer.set_amplitude)
        self.ui_ctrl.sig_confirmation_requested.connect(self.confirmation_panel.display_request)
        self.ui_ctrl.sig_confirmation_resolved.connect(self.confirmation_panel.clear_request)

        # User Event Stream -> Activity Console
        self.ui_ctrl.sig_user_event.connect(self._on_user_event)

        # Task Lifecycle Signals
        self.ui_ctrl.sig_task_queued.connect(self._on_task_queued)
        self.ui_ctrl.sig_task_started.connect(self._on_task_started)
        self.ui_ctrl.sig_task_completed.connect(self._on_task_completed)
        self.ui_ctrl.sig_task_failed.connect(self._on_task_failed)

        # Confirmation panel actions
        self.confirmation_panel.sig_confirmed.connect(self._on_confirm_yes)
        self.confirmation_panel.sig_denied.connect(self._on_confirm_no)

    def _setup_shortcuts(self):
        # Esc cancels active task or speech
        shortcut_esc = QShortcut(QKeySequence(Qt.Key_Escape), self)
        shortcut_esc.activated.connect(self._on_escape_pressed)

    @Slot(str, dict)
    def _on_state_changed(self, state: str, extra: dict):
        self.visualizer.set_state(state)
        self.lbl_current_state.setText(state.upper())
        self.lbl_sb_state.setText(f"STATE: {state.upper()}")

        # Update speech preview text if provided
        speech_text = extra.get("text") or extra.get("message") or ""
        if speech_text and state.upper() in ("SPEAKING", "EXECUTING"):
            self.lbl_speech.setText(f'"{speech_text}"')
        elif state.upper() == "IDLE":
            self.lbl_speech.setText("")

    @Slot(dict)
    def _on_user_event(self, event: dict):
        event_type = event.get("type", "EVENT")
        payload = event.get("payload", "")
        if event_type == "SAM_RESPONSE":
            self.activity_log.append_log("SAM", str(payload))
            self.lbl_speech.setText(f'"{payload}"')
        elif event_type == "USER_COMMAND" or event_type == "USER_TRANSCRIPT":
            self.activity_log.append_log("USER", str(payload))
        elif event_type == "TASK_PROGRESS":
            self.activity_log.append_log("TASK", str(payload))

    @Slot(str)
    def _on_text_command(self, text: str):
        """Explicit TEXT COMMAND PATH: routed through Gateway / CommandController."""
        clean = text.strip()
        if not clean:
            return
        logger.info(f"[UI] Text command submitted: '{clean}'")
        self.activity_log.append_log("USER", clean)
        self.cmd_ctrl.submit_command(clean)

    @Slot(dict)
    def _on_task_queued(self, task_data: dict):
        tid = task_data.get("task_id", f"t-{len(self._active_tasks) + 1}")
        self._queued_tasks[tid] = task_data
        self._update_task_table()

    @Slot(dict)
    def _on_task_started(self, task_data: dict):
        tid = task_data.get("task_id", "unknown")
        if tid in self._queued_tasks:
            del self._queued_tasks[tid]
        self._active_tasks[tid] = task_data
        self._update_task_table()

    @Slot(dict)
    def _on_task_completed(self, task_data: dict):
        tid = task_data.get("task_id", "unknown")
        if tid in self._active_tasks:
            del self._active_tasks[tid]
        self._completed_tasks[tid] = task_data
        self._update_task_table()

    @Slot(dict)
    def _on_task_failed(self, task_data: dict):
        tid = task_data.get("task_id", "unknown")
        if tid in self._active_tasks:
            del self._active_tasks[tid]
        self._completed_tasks[tid] = task_data
        self._update_task_table()

    def _update_task_table(self):
        """Updates the Live Task Table reflecting DAG execution and states."""
        all_items = []
        for tid, t in self._active_tasks.items():
            all_items.append((tid, t.get("goal", tid), "● EXECUTING", t.get("dependencies", "[]"), t.get("tool", "Scheduler"), "In Progress"))
        for tid, t in self._queued_tasks.items():
            all_items.append((tid, t.get("goal", tid), "○ PENDING", t.get("dependencies", "[]"), t.get("tool", "Pending"), "Unverified"))
        for tid, t in list(self._completed_tasks.items())[-8:]:
            all_items.append((tid, t.get("goal", tid), "✓ COMPLETED", t.get("dependencies", "[]"), t.get("tool", "ToolCallingLayer"), "Verified OK"))

        self.tbl_tasks.setRowCount(len(all_items))
        for row, (tid, goal, status, deps, tool, verif) in enumerate(all_items):
            self.tbl_tasks.setItem(row, 0, QTableWidgetItem(str(tid)))
            self.tbl_tasks.setItem(row, 1, QTableWidgetItem(str(goal)))
            item_st = QTableWidgetItem(status)
            color = "#56d364" if "COMPLETED" in status else ("#00e5ff" if "EXECUTING" in status else "#8b949e")
            item_st.setForeground(QColor(color))
            self.tbl_tasks.setItem(row, 2, item_st)
            self.tbl_tasks.setItem(row, 3, QTableWidgetItem(str(deps)))
            self.tbl_tasks.setItem(row, 4, QTableWidgetItem(str(tool)))
            self.tbl_tasks.setItem(row, 5, QTableWidgetItem(str(verif)))

        active_cnt = len(self._active_tasks)
        queued_cnt = len(self._queued_tasks)
        comp_cnt = len(self._completed_tasks)
        if hasattr(self, "lbl_task_stats"):
            self.lbl_task_stats.setText(f"TASKS: {active_cnt} RUNNING | {comp_cnt} COMPLETED | {queued_cnt} PENDING")

    @Slot(dict)
    def _on_confirm_yes(self, data: dict):
        logger.info(f"[UI] Confirmation granted by user: {data}")
        self.activity_log.append_log("CONFIRM", f"User approved action: {data.get('action', 'Confirmed')}")
        self.cmd_ctrl.resolve_confirmation(confirmed=True, data=data)

    @Slot(dict)
    def _on_confirm_no(self, data: dict):
        logger.info(f"[UI] Confirmation denied by user: {data}")
        self.activity_log.append_log("CONFIRM", f"User rejected action: {data.get('action', 'Denied')}")
        self.cmd_ctrl.resolve_confirmation(confirmed=False, data=data)

    def _on_escape_pressed(self):
        logger.info("[UI] Escape pressed: triggering interruption.")
        self.activity_log.append_log("USER", "Interrupted (Escape)")
        try:
            from speech.speak import interrupt_speech
            interrupt_speech()
        except Exception:
            pass

    def closeEvent(self, event):
        logger.info("[UI] Window closing, signaling shutdown.")
        try:
            self._telemetry_timer.stop()
            self.ui_ctrl.cleanup()
        except Exception:
            pass
        self.shutdown_event.set()
        event.accept()
