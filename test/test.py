from backend.llm_adapter import GEMINI_MODEL_NAME, get_llm

client = get_llm(provider="gemini")

response = client.models.generate_content(
    model=GEMINI_MODEL_NAME,
    contents="Hey! Gemini setup is working. Confirm?",
)
print(response.text)
