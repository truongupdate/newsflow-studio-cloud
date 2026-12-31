"""Quick test of AI Script Generator without API key."""

from app.services.ai_script import ScriptTemplates

print("=" * 60)
print("AI Script Generator - Template Demo")
print("=" * 60)
print()

# List templates
templates = ScriptTemplates.list_templates()
print(f"Available Templates: {len(templates)}\n")

for i, t in enumerate(templates, 1):
    print(f"{i}. {t['name'].replace('_', ' ').title()}")
    print(f"   Best for: {t['best_for']}")

print("\n" + "=" * 60)
print("Example: Tutorial 3 Steps Template")
print("=" * 60)

template = ScriptTemplates.get_template("tutorial_3_steps")
print("\nStructure:")
print(template["structure"])

print("\nExample:")
print(template["example"])

print("\n" + "=" * 60)
print("Filling Template with Custom Content")
print("=" * 60)

filled = ScriptTemplates.fill_template(
    "tutorial_3_steps",
    skill_name="Python programming",
    benefit="5x faster",
    step1="Learn the basics: variables, loops, functions",
    step2="Practice with small projects daily",
    step3="Read and debug others' code",
    bonus_tip="Join Python communities for support"
)

print("\nGenerated Script:")
print(filled)

print("\n" + "=" * 60)
print("Test Complete!")
print("=" * 60)
print("\nTo use AI generation:")
print("1. Set OPENAI_API_KEY environment variable")
print("2. Run: streamlit run streamlit_app.py")
print("3. Navigate to 'AI Script Generator' tab")
