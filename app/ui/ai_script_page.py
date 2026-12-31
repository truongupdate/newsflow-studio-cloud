"""AI Script Generator UI."""

import streamlit as st
import os
from pathlib import Path

from app.services.ai_script import AIScriptGenerator, ScriptTemplates, ContentType


def render_ai_script_page():
    """Render AI script generator page."""
    
    st.title("🤖 AI Script Generator")
    st.markdown("Generate professional video scripts using AI")
    
    # Check API key
    api_key = os.getenv("OPENAI_API_KEY")
    
    if not api_key:
        st.error("⚠️ OpenAI API key not configured!")
        st.info("Set OPENAI_API_KEY environment variable to use this feature.")
        
        with st.expander("How to get an API key"):
            st.markdown("""
            1. Go to https://platform.openai.com/api-keys
            2. Create a new API key
            3. Set it as environment variable: `OPENAI_API_KEY=sk-...`
            4. Restart the app
            """)
        return
    
    # Initialize generator
    if "ai_generator" not in st.session_state:
        st.session_state.ai_generator = AIScriptGenerator(api_key=api_key)
    
    generator = st.session_state.ai_generator
    
    # Tabs
    tab1, tab2, tab3 = st.tabs(["🎬 Generate Script", "📋 Templates", "✏️ Improve Script"])
    
    with tab1:
        render_generate_tab(generator)
    
    with tab2:
        render_templates_tab()
    
    with tab3:
        render_improve_tab(generator)


def render_generate_tab(generator: AIScriptGenerator):
    """Render script generation tab."""
    
    st.subheader("Generate New Script")
    
    col1, col2 = st.columns([2, 1])
    
    with col1:
        topic = st.text_input(
            "Video Topic/Title",
            placeholder="e.g., How I learned Python in 30 days",
            help="The main topic or title of your video"
        )
    
    with col2:
        duration = st.slider(
            "Duration (seconds)",
            min_value=15,
            max_value=180,
            value=60,
            step=15
        )
    
    col1, col2, col3 = st.columns(3)
    
    with col1:
        content_type = st.selectbox(
            "Content Type",
            options=["story", "news", "tutorial", "funny", "educational", "product_review"],
            help="Type of content to generate"
        )
    
    with col2:
        tone = st.selectbox(
            "Tone",
            options=["engaging", "professional", "funny", "educational", "inspirational"],
            help="Tone of voice for the script"
        )
    
    with col3:
        target_audience = st.text_input(
            "Target Audience",
            value="social media users",
            help="Who is this video for?"
        )
    
    additional_context = st.text_area(
        "Additional Context (Optional)",
        placeholder="Any specific requirements, style preferences, or context...",
        help="Extra instructions for the AI"
    )
    
    if st.button("✨ Generate Script", type="primary", use_container_width=True):
        if not topic:
            st.error("Please enter a topic")
            return
        
        with st.spinner("Generating script... This may take 10-30 seconds"):
            try:
                result = generator.generate_script(
                    topic=topic,
                    content_type=content_type,
                    duration_seconds=duration,
                    tone=tone,
                    target_audience=target_audience,
                    additional_context=additional_context
                )
                
                st.session_state.last_generated_script = result
                st.success("✅ Script generated!")
                
                # Display results
                display_script_result(result, topic, duration)
                
            except Exception as e:
                st.error(f"Failed to generate script: {e}")
    
    # Show last generated script if exists
    if "last_generated_script" in st.session_state:
        st.divider()
        st.subheader("Last Generated Script")
        display_script_result(
            st.session_state.last_generated_script,
            st.session_state.get("last_topic", "Generated Script"),
            st.session_state.get("last_duration", 60)
        )


def display_script_result(result: dict, topic: str, duration: int):
    """Display generated script result."""
    
    # Full script
    st.markdown("### 📝 Full Script")
    script_text = result.get("full_script", "")
    st.text_area(
        "Script",
        value=script_text,
        height=300,
        key=f"script_display_{hash(script_text)}"
    )
    
    # Download button
    col1, col2, col3 = st.columns([1, 1, 2])
    with col1:
        st.download_button(
            "💾 Download Script",
            data=script_text,
            file_name=f"{topic.replace(' ', '_')}_script.txt",
            mime="text/plain"
        )
    
    with col2:
        if st.button("📋 Copy to Clipboard"):
            st.code(script_text, language=None)
            st.info("Script displayed above - copy manually")
    
    # Structured sections
    with st.expander("📊 Script Breakdown"):
        
        if result.get("hook"):
            st.markdown("**🎣 Hook**")
            st.info(result["hook"])
        
        if result.get("main_content"):
            st.markdown("**📖 Main Content**")
            st.write(result["main_content"])
        
        if result.get("key_points"):
            st.markdown("**🎯 Key Points**")
            st.write(result["key_points"])
        
        if result.get("cta"):
            st.markdown("**📣 Call to Action**")
            st.success(result["cta"])
    
    # Metadata
    with st.expander("ℹ️ Metadata"):
        st.json({
            "topic": topic,
            "duration": duration,
            "word_count": len(script_text.split()),
            "char_count": len(script_text)
        })


def render_templates_tab():
    """Render templates tab."""
    
    st.subheader("Script Templates")
    st.markdown("Pre-built templates for quick content creation")
    
    templates = ScriptTemplates.list_templates()
    
    for template_info in templates:
        with st.expander(f"📋 {template_info['name'].replace('_', ' ').title()}"):
            st.markdown(f"**Best for:** {template_info['best_for']}")
            st.markdown(f"**Description:** {template_info['description']}")
            
            template = ScriptTemplates.get_template(template_info['name'])
            
            st.markdown("**Structure:**")
            st.code(template['structure'], language=None)
            
            st.markdown("**Example:**")
            st.info(template['example'])
            
            if st.button(f"Use This Template", key=f"use_{template_info['name']}"):
                st.session_state.selected_template = template_info['name']
                st.success(f"Template '{template_info['name']}' selected! Fill in the details below.")
    
    # Template filler
    if "selected_template" in st.session_state:
        st.divider()
        st.subheader("Fill Template")
        
        template_name = st.session_state.selected_template
        template = ScriptTemplates.get_template(template_name)
        
        st.markdown(f"**Template:** {template_name.replace('_', ' ').title()}")
        
        # Get variables
        variables = template.get('variables', [])
        
        if variables:
            values = {}
            for var in variables:
                values[var] = st.text_input(
                    var.replace('_', ' ').title(),
                    key=f"template_var_{var}"
                )
            
            if st.button("Generate from Template"):
                filled = ScriptTemplates.fill_template(template_name, **values)
                st.markdown("### Generated Script")
                st.text_area("Script", value=filled, height=300)
                st.download_button(
                    "Download",
                    data=filled,
                    file_name=f"{template_name}_script.txt"
                )


def render_improve_tab(generator: AIScriptGenerator):
    """Render script improvement tab."""
    
    st.subheader("Improve Existing Script")
    st.markdown("Get AI feedback and improvements on your script")
    
    original_script = st.text_area(
        "Original Script",
        placeholder="Paste your script here...",
        height=200
    )
    
    feedback = st.text_area(
        "What to Improve",
        placeholder="e.g., Make it more engaging, shorten the intro, add more emotion...",
        help="Specific improvements you want"
    )
    
    if st.button("✨ Improve Script", type="primary"):
        if not original_script:
            st.error("Please paste a script")
            return
        
        if not feedback:
            st.error("Please describe what improvements you want")
            return
        
        with st.spinner("Improving script..."):
            try:
                improved = generator.improve_script(original_script, feedback)
                
                st.success("✅ Script improved!")
                
                col1, col2 = st.columns(2)
                
                with col1:
                    st.markdown("### Original")
                    st.text_area("Original", value=original_script, height=300, key="original")
                
                with col2:
                    st.markdown("### Improved")
                    st.text_area("Improved", value=improved, height=300, key="improved")
                
                st.download_button(
                    "💾 Download Improved Script",
                    data=improved,
                    file_name="improved_script.txt"
                )
                
            except Exception as e:
                st.error(f"Failed to improve script: {e}")
