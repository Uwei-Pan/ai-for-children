"""Embed the 24 strength definitions (no student data) as a second retrieval signal.

Each strength contributes its child-friendly description, observable behaviours,
semantic cues and behaviour indicators as separate short texts. Used to add a
candidate when the labelled examples miss the right strength.
"""

from common import require_api_key
from services.rag_service import embed_texts, save_store
from services.strength_service import get_strength_definition_by_name

from build_augment import STRENGTHS


def main() -> None:
    items = []
    for name in STRENGTHS:
        definition = get_strength_definition_by_name(name) or {}
        texts = [definition.get("child_friendly_description", ""), definition.get("core_definition", "")]
        for key in ("observable_behaviors", "semantic_cues", "behavior_indicators"):
            texts += list(definition.get(key) or [])
        for index, text in enumerate(t for t in texts if t):
            items.append({"id": f"def-{name}-{index}", "text": text, "label": name, "source": "definition", "student_id": ""})
    save_store("strength_defs", items, embed_texts([item["text"] for item in items], require_api_key()))
    print(f"品格定義：{len(items)} 筆")


if __name__ == "__main__":
    main()
