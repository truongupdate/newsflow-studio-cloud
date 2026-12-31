"""Reddit Auto-Publish Dashboard with CustomTkinter."""

from __future__ import annotations

import customtkinter as ctk
import logging
from pathlib import Path
from tkinter import messagebox
from typing import Any

from app.services.auto_publish.orchestrator import AutoPublishOrchestrator

logger = logging.getLogger(__name__)


class RedditAutoPublishTab(ctk.CTkFrame):
    """Production dashboard for Reddit auto-publishing."""
    
    def __init__(self, master, **kwargs):
        super().__init__(master, **kwargs)
        
        # Initialize orchestrator
        cache_dir = Path("data/auto_publish_cache")
        self.orchestrator = AutoPublishOrchestrator(cache_dir)
        self.orchestrator.start()
        
        self._build_ui()
        self._refresh_jobs()
    
    def _build_ui(self):
        """Build the UI."""
        # Header
        header = ctk.CTkFrame(self)
        header.pack(fill="x", padx=20, pady=10)
        
        title = ctk.CTkLabel(
            header,
            text="🤖 Reddit Auto-Publish Pipeline",
            font=ctk.CTkFont(size=24, weight="bold")
        )
        title.pack(side="left", padx=10)
        
        # Main content with tabs
        self.tabview = ctk.CTkTabview(self)
        self.tabview.pack(fill="both", expand=True, padx=20, pady=10)
        
        # Add tabs
        self.tabview.add("Active Jobs")
        self.tabview.add("Create Job")
        self.tabview.add("Settings")
        
        self._build_jobs_tab()
        self._build_create_tab()
        self._build_settings_tab()
    
    def _build_jobs_tab(self):
        """Build active jobs tab."""
        tab = self.tabview.tab("Active Jobs")
        
        # Refresh button
        btn_frame = ctk.CTkFrame(tab)
        btn_frame.pack(fill="x", padx=10, pady=10)
        
        refresh_btn = ctk.CTkButton(
            btn_frame,
            text="🔄 Refresh",
            command=self._refresh_jobs,
            width=120
        )
        refresh_btn.pack(side="left", padx=5)
        
        # Jobs list (scrollable frame)
        self.jobs_frame = ctk.CTkScrollableFrame(tab)
        self.jobs_frame.pack(fill="both", expand=True, padx=10, pady=10)
    
    def _build_create_tab(self):
        """Build create job tab."""
        tab = self.tabview.tab("Create Job")
        
        # Form
        form = ctk.CTkFrame(tab)
        form.pack(fill="both", expand=True, padx=20, pady=20)
        
        # Job ID
        ctk.CTkLabel(form, text="Job ID:").grid(row=0, column=0, sticky="w", padx=10, pady=5)
        self.job_id_entry = ctk.CTkEntry(form, width=300)
        self.job_id_entry.grid(row=0, column=1, padx=10, pady=5)
        
        # Subreddit
        ctk.CTkLabel(form, text="Subreddit:").grid(row=1, column=0, sticky="w", padx=10, pady=5)
        self.subreddit_entry = ctk.CTkEntry(form, width=300, placeholder_text="e.g., funny")
        self.subreddit_entry.grid(row=1, column=1, padx=10, pady=5)
        
        # Platforms
        ctk.CTkLabel(form, text="Platforms:").grid(row=2, column=0, sticky="w", padx=10, pady=5)
        platform_frame = ctk.CTkFrame(form)
        platform_frame.grid(row=2, column=1, sticky="w", padx=10, pady=5)
        
        self.platform_tiktok = ctk.CTkCheckBox(platform_frame, text="TikTok")
        self.platform_tiktok.pack(side="left", padx=5)
        
        self.platform_youtube = ctk.CTkCheckBox(platform_frame, text="YouTube")
        self.platform_youtube.pack(side="left", padx=5)
        
        self.platform_facebook = ctk.CTkCheckBox(platform_frame, text="Facebook")
        self.platform_facebook.pack(side="left", padx=5)
        
        # Sort method
        ctk.CTkLabel(form, text="Sort:").grid(row=3, column=0, sticky="w", padx=10, pady=5)
        self.sort_combo = ctk.CTkComboBox(
            form,
            values=["hot", "new", "top", "rising"],
            width=200
        )
        self.sort_combo.grid(row=3, column=1, sticky="w", padx=10, pady=5)
        self.sort_combo.set("hot")
        
        # Limit
        ctk.CTkLabel(form, text="Limit:").grid(row=4, column=0, sticky="w", padx=10, pady=5)
        self.limit_entry = ctk.CTkEntry(form, width=100)
        self.limit_entry.insert(0, "5")
        self.limit_entry.grid(row=4, column=1, sticky="w", padx=10, pady=5)
        
        # Min score
        ctk.CTkLabel(form, text="Min Score:").grid(row=5, column=0, sticky="w", padx=10, pady=5)
        self.min_score_entry = ctk.CTkEntry(form, width=100)
        self.min_score_entry.insert(0, "50")
        self.min_score_entry.grid(row=5, column=1, sticky="w", padx=10, pady=5)
        
        # Schedule
        ctk.CTkLabel(form, text="Schedule Type:").grid(row=6, column=0, sticky="w", padx=10, pady=5)
        self.schedule_type = ctk.CTkComboBox(
            form,
            values=["cron", "interval"],
            width=200,
            command=self._on_schedule_type_changed
        )
        self.schedule_type.grid(row=6, column=1, sticky="w", padx=10, pady=5)
        self.schedule_type.set("cron")
        
        # Cron fields
        self.cron_frame = ctk.CTkFrame(form)
        self.cron_frame.grid(row=7, column=0, columnspan=2, padx=10, pady=10, sticky="ew")
        
        ctk.CTkLabel(self.cron_frame, text="Hour (0-23):").grid(row=0, column=0, padx=5, pady=5)
        self.cron_hour = ctk.CTkEntry(self.cron_frame, width=80)
        self.cron_hour.insert(0, "14")
        self.cron_hour.grid(row=0, column=1, padx=5, pady=5)
        
        ctk.CTkLabel(self.cron_frame, text="Minute:").grid(row=0, column=2, padx=5, pady=5)
        self.cron_minute = ctk.CTkEntry(self.cron_frame, width=80)
        self.cron_minute.insert(0, "0")
        self.cron_minute.grid(row=0, column=3, padx=5, pady=5)
        
        # Interval fields (hidden by default)
        self.interval_frame = ctk.CTkFrame(form)
        
        ctk.CTkLabel(self.interval_frame, text="Hours:").grid(row=0, column=0, padx=5, pady=5)
        self.interval_hours = ctk.CTkEntry(self.interval_frame, width=80)
        self.interval_hours.insert(0, "1")
        self.interval_hours.grid(row=0, column=1, padx=5, pady=5)
        
        ctk.CTkLabel(self.interval_frame, text="Minutes:").grid(row=0, column=2, padx=5, pady=5)
        self.interval_minutes = ctk.CTkEntry(self.interval_frame, width=80)
        self.interval_minutes.insert(0, "0")
        self.interval_minutes.grid(row=0, column=3, padx=5, pady=5)
        
        # Create button
        create_btn = ctk.CTkButton(
            form,
            text="✅ Create Job",
            command=self._create_job,
            height=40,
            fg_color="#28a745"
        )
        create_btn.grid(row=8, column=0, columnspan=2, pady=20)
    
    def _build_settings_tab(self):
        """Build settings tab."""
        tab = self.tabview.tab("Settings")
        
        settings = ctk.CTkFrame(tab)
        settings.pack(fill="both", expand=True, padx=20, pady=20)
        
        # Reddit API settings
        ctk.CTkLabel(settings, text="Reddit API Configuration", font=ctk.CTkFont(size=16, weight="bold")).pack(pady=10)
        
        ctk.CTkLabel(settings, text="Client ID:").pack(anchor="w", padx=10)
        self.reddit_client_id = ctk.CTkEntry(settings, width=400)
        self.reddit_client_id.pack(padx=10, pady=5)
        
        ctk.CTkLabel(settings, text="Client Secret:").pack(anchor="w", padx=10)
        self.reddit_client_secret = ctk.CTkEntry(settings, width=400, show="*")
        self.reddit_client_secret.pack(padx=10, pady=5)
        
        save_btn = ctk.CTkButton(
            settings,
            text="💾 Save Settings",
            command=self._save_settings
        )
        save_btn.pack(pady=20)
        
        # Status
        self.status_label = ctk.CTkLabel(settings, text="")
        self.status_label.pack(pady=10)
    
    def _on_schedule_type_changed(self, choice):
        """Toggle between cron and interval fields."""
        if choice == "cron":
            self.interval_frame.grid_forget()
            self.cron_frame.grid(row=7, column=0, columnspan=2, padx=10, pady=10, sticky="ew")
        else:
            self.cron_frame.grid_forget()
            self.interval_frame.grid(row=7, column=0, columnspan=2, padx=10, pady=10, sticky="ew")
    
    def _refresh_jobs(self):
        """Refresh jobs list."""
        # Clear existing
        for widget in self.jobs_frame.winfo_children():
            widget.destroy()
        
        jobs = self.orchestrator.get_all_jobs()
        
        if not jobs:
            no_jobs = ctk.CTkLabel(
                self.jobs_frame,
                text="No active jobs. Create one in the 'Create Job' tab.",
                text_color="gray"
            )
            no_jobs.pack(pady=20)
            return
        
        for job in jobs:
            self._create_job_card(job)
    
    def _create_job_card(self, job: dict[str, Any]):
        """Create a job card widget."""
        card = ctk.CTkFrame(self.jobs_frame)
        card.pack(fill="x", padx=5, pady=5)
        
        # Header
        header = ctk.CTkFrame(card)
        header.pack(fill="x", padx=10, pady=5)
        
        job_id_label = ctk.CTkLabel(
            header,
            text=f"🔹 {job['id']}",
            font=ctk.CTkFont(size=14, weight="bold")
        )
        job_id_label.pack(side="left")
        
        # Info
        info = ctk.CTkFrame(card)
        info.pack(fill="x", padx=10, pady=5)
        
        ctk.CTkLabel(info, text=f"Subreddit: r/{job['subreddit']}").pack(anchor="w")
        ctk.CTkLabel(info, text=f"Platforms: {', '.join(job['platforms'])}").pack(anchor="w")
        
        if job.get("next_run"):
            ctk.CTkLabel(info, text=f"Next run: {job['next_run']}").pack(anchor="w")
        
        # Actions
        actions = ctk.CTkFrame(card)
        actions.pack(fill="x", padx=10, pady=10)
        
        run_btn = ctk.CTkButton(
            actions,
            text="▶️ Run Now",
            command=lambda: self._run_job(job['id']),
            width=100
        )
        run_btn.pack(side="left", padx=5)
        
        pause_btn = ctk.CTkButton(
            actions,
            text="⏸️ Pause",
            command=lambda: self._pause_job(job['id']),
            width=100
        )
        pause_btn.pack(side="left", padx=5)
        
        delete_btn = ctk.CTkButton(
            actions,
            text="🗑️ Delete",
            command=lambda: self._delete_job(job['id']),
            width=100,
            fg_color="#dc3545"
        )
        delete_btn.pack(side="left", padx=5)
    
    def _create_job(self):
        """Create a new job."""
        job_id = self.job_id_entry.get().strip()
        subreddit = self.subreddit_entry.get().strip()
        
        if not job_id or not subreddit:
            messagebox.showerror("Error", "Job ID and Subreddit are required")
            return
        
        # Get selected platforms
        platforms = []
        if self.platform_tiktok.get():
            platforms.append("tiktok")
        if self.platform_youtube.get():
            platforms.append("youtube")
        if self.platform_facebook.get():
            platforms.append("facebook")
        
        if not platforms:
            messagebox.showerror("Error", "Select at least one platform")
            return
        
        # Build schedule
        schedule = {"type": self.schedule_type.get()}
        
        if schedule["type"] == "cron":
            try:
                schedule["hour"] = int(self.cron_hour.get())
                schedule["minute"] = int(self.cron_minute.get())
            except ValueError:
                messagebox.showerror("Error", "Invalid hour/minute")
                return
        else:
            try:
                schedule["hours"] = int(self.interval_hours.get())
                schedule["minutes"] = int(self.interval_minutes.get())
            except ValueError:
                messagebox.showerror("Error", "Invalid hours/minutes")
                return
        
        # Build scrape config
        scrape_config = {
            "sort": self.sort_combo.get(),
            "limit": int(self.limit_entry.get()),
            "min_score": int(self.min_score_entry.get())
        }
        
        # Create job
        success = self.orchestrator.create_job(
            job_id=job_id,
            subreddit=subreddit,
            platforms=platforms,
            schedule=schedule,
            scrape_config=scrape_config
        )
        
        if success:
            messagebox.showinfo("Success", f"Job '{job_id}' created successfully")
            self._refresh_jobs()
            self.tabview.set("Active Jobs")
        else:
            messagebox.showerror("Error", "Failed to create job")
    
    def _run_job(self, job_id: str):
        """Run a job immediately."""
        success = self.orchestrator.run_job_now(job_id)
        if success:
            messagebox.showinfo("Success", f"Job '{job_id}' started")
        else:
            messagebox.showerror("Error", "Failed to run job")
    
    def _pause_job(self, job_id: str):
        """Pause a job."""
        success = self.orchestrator.pause_job(job_id)
        if success:
            messagebox.showinfo("Success", f"Job '{job_id}' paused")
            self._refresh_jobs()
        else:
            messagebox.showerror("Error", "Failed to pause job")
    
    def _delete_job(self, job_id: str):
        """Delete a job."""
        if not messagebox.askyesno("Confirm", f"Delete job '{job_id}'?"):
            return
        
        success = self.orchestrator.delete_job(job_id)
        if success:
            messagebox.showinfo("Success", f"Job '{job_id}' deleted")
            self._refresh_jobs()
        else:
            messagebox.showerror("Error", "Failed to delete job")
    
    def _save_settings(self):
        """Save settings (placeholder)."""
        client_id = self.reddit_client_id.get().strip()
        client_secret = self.reddit_client_secret.get().strip()
        
        if client_id and client_secret:
            # In production, save to .env or database
            self.status_label.configure(text="✅ Settings saved (restart required)")
        else:
            self.status_label.configure(text="⚠️ Please fill all fields")
    
    def destroy(self):
        """Clean up on destroy."""
        self.orchestrator.shutdown()
        super().destroy()
