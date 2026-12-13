**SHIP after fixes**

Spell still crashes on malformed Ollama pin responses. `{"models":[null]}` raises `AttributeError` instead of returning exit 3. Invalid UTF-8 also escapes the pin error handler. Route both through `SpellLLMError`. [spell_llm.py](/home/ivy/Work/antenna/src/antenna/spell_llm.py:81)

47 offline tests passed, and the halves baseline matched on two synthetic future days. Live Ollama and disk-backed checks were unverified. No edits or personal logs accessed.