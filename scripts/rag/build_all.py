"""Build the RAG knowledge bases: python scripts/rag/build_all.py

1. strength_kb_real / reply_kb_real from anonymised records and hand-written seeds
2. AI-generated extra sentences and replies (cached in augment.json)
3. strength_kb / reply_kb = real + generated (what the app uses by default)
4. strength_defs from the 24 strength definitions (extra candidate signal)
5. teacher-confirmed sentences marked shareable (add_teacher_feedback.py)
"""

import add_teacher_feedback
import build_augment
import build_definition_kb
import build_reply_kb
import build_strength_kb
import merge_augment

if __name__ == "__main__":
    build_strength_kb.main()
    build_reply_kb.main()
    build_augment.main()
    merge_augment.main()
    build_definition_kb.main()
    add_teacher_feedback.main()
