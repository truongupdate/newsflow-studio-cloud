"""Streamlit app for AI Script Generator & Video Automation.

Run with: streamlit run streamlit_app.py
"""

import logging
import os
import sys
from datetime import datetime
from pathlib import Path

import streamlit as st

# Page config
st.set_page_config(
    page_title="AI Script Generator",
    page_icon="🎬",
    layout="wide",
    initial_sidebar_state="expanded"
)


def _setup_file_logging() -> Path:
    """Configure root logger to write a NEW log file each time the app launches.

    File name: logs/streamlit_app/streamlit_app_YYYY-MM-DD_HHMMSS_<pid>.log
    """
    logs_dir = Path(__file__).resolve().parent / "logs" / "streamlit_app"
    logs_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    log_path = logs_dir / f"streamlit_app_{timestamp}_pid{os.getpid()}.log"

    root = logging.getLogger()
    root.setLevel(logging.INFO)

    if not any(getattr(h, "_streamlit_file_log", False) for h in root.handlers):
        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
        )
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setFormatter(formatter)
        file_handler._streamlit_file_log = True  # type: ignore[attr-defined]
        root.addHandler(file_handler)

        if not any(getattr(h, "_streamlit_console_log", False) for h in root.handlers):
            console = logging.StreamHandler(sys.stdout)
            console.setFormatter(formatter)
            console._streamlit_console_log = True  # type: ignore[attr-defined]
            root.addHandler(console)

    return log_path


LOG_FILE_PATH = _setup_file_logging()
logger = logging.getLogger("streamlit_app")
logger.info("Streamlit app starting | log file: %s", LOG_FILE_PATH)

# Import UI pages
from app.ui.ai_script_page import render_ai_script_page


def main():
    """Main Streamlit app."""

    # Sidebar navigation
    with st.sidebar:
        st.title("🎬 Video AI Studio")
        st.markdown("---")

        page = st.radio(
            "Navigate",
            options=[
                "🤖 AI Script Generator",
                "📹 Video Workflow",
                "🎯 Reddit to Video",
                "⚙️ Settings"
            ],
            label_visibility="collapsed"
        )

        st.markdown("---")
        st.caption("Powered by OpenAI GPT-4")
        st.caption(f"📝 Logs: `{LOG_FILE_PATH.name}`")

    logger.info("Navigated to page: %s", page)

    # Route to pages
    try:
        if "AI Script Generator" in page:
            render_ai_script_page()
        elif "Video Workflow" in page:
            render_video_workflow_page()
        elif "Reddit to Video" in page:
            render_reddit_to_video_page()
        elif "Settings" in page:
            render_settings_page()
    except Exception:
        logger.exception("Unhandled error while rendering page: %s", page)
        st.error("Đã có lỗi xảy ra. Xem chi tiết trong file log.")
        raise


def render_video_workflow_page():
    """Render video workflow page."""
    st.title("📹 Automated Video Workflow")
    st.markdown("Topic → Script → Video (Coming Soon)")
    
    st.info("This feature will automate the entire video creation process.")
    
    with st.expander("How it works"):
        st.markdown("""
        1. **Enter Topic** - What's your video about?
        2. **AI Generates Script** - Professional script created
        3. **Video Generation** - Visuals created automatically
        4. **Ready to Publish** - Download and share
        """)


def render_reddit_to_video_page():
    """Render Reddit to video page."""
    st.title("🎯 Reddit to Video")
    st.markdown("Turn viral Reddit posts into engaging videos")
    
    st.info("Connect your Reddit account to automatically create videos from trending posts.")
    
    reddit_url = st.text_input(
        "Reddit Post URL",
        placeholder="https://www.reddit.com/r/AskReddit/comments/..."
    )
    
    if st.button("🎬 Create Video"):
        if reddit_url:
            st.warning("Reddit integration coming soon!")
        else:
            st.error("Please enter a Reddit URL")


def render_settings_page():
    """Render settings page."""
    st.title("⚙️ Settings")
    
    st.subheader("API Configuration")
    
    openai_key = st.text_input(
        "OpenAI API Key",
        type="password",
        placeholder="sk-...",
        help="Get your API key from https://platform.openai.com/api-keys"
    )
    
    if openai_key:
        st.success("✅ API key configured (in session only)")
        st.info("💡 For permanent setup, set OPENAI_API_KEY environment variable")
    
    st.subheader("Generation Settings")
    
    default_model = st.selectbox(
        "Default AI Model",
        options=["gpt-4o-mini", "gpt-4o", "gpt-3.5-turbo"],
        help="Model for script generation"
    )
    
    default_tone = st.selectbox(
        "Default Tone",
        options=["engaging", "professional", "funny", "educational", "inspirational"]
    )
    
    if st.button("Save Settings"):
        st.success("Settings saved to session")


if __name__ == "__main__":
    main()
