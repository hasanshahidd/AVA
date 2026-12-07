# Third-party notices

Work in this repository that re-implements or adapts third-party material, with its licence.

## DeepEval (algorithms re-implemented, no code or package used)

- Where: `backend/grc/modules/ai_evaluations/metrics.py` (LLM evaluation metrics: answer relevancy, faithfulness,
  hallucination, bias, toxicity, and G-Eval criteria scoring).
- Source: DeepEval, https://github.com/confident-ai/deepeval, Copyright (c) Confident AI.
- Licence: Apache License, Version 2.0, http://www.apache.org/licenses/LICENSE-2.0
- What was taken: the published metric algorithms (extraction of statements / claims / truths / opinions, per-item
  verdicts, ratio scoring, and the criteria -> evaluation steps -> score flow). The prompts and code are CAIVA's own.
- G-Eval method: Liu et al., "G-Eval: NLG Evaluation using GPT-4 with Better Human Alignment", 2023.
