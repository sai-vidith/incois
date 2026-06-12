import os, sys
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)
from agent.llm_router import LLMRouter

r = LLMRouter()
print(f"Ollama available: {r.ollama_available}")
print(f"Translation cache: {len(r.cache)} words")
print(f"Rejection cache: {len(r.rejection_cache)} words")

words = ["bathymetry", "monsoon", "cyclogenesis", "tsunami", "phytoplankton"]
results, provider, _, _ = r.translate_batch(words)

print(f"\nProvider used: {provider}")
print(f"Results: {len(results)} terms returned\n")

for x in results:
    w = x.get("word", "?")
    h = x.get("hindi_word", "?")
    m = x.get("meaning", "?")[:60]
    hm = x.get("hindi_meaning", "?")[:60]
    d = x.get("domain", "?")
    print(f"  {w}")
    print(f"    Hindi: {h}")
    print(f"    Meaning: {m}")
    print(f"    Hindi Meaning: {hm}")
    print(f"    Domain: {d}")
    print()
