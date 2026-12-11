# Token optimization approaches

## What is implemented

The chat builder reduces repeated prompt text and limits old conversation
history before calling Ollama:

- Empty saved-preference and canonical-date fields are omitted. Non-empty
  preferences and dates extracted from the current request are still passed.
- The generic per-turn instruction was removed because it repeated the system
  prompt. The current request is still clearly labeled.
- History remains capped at eight messages, with each message capped at 2,000
  characters. If the prompt estimate exceeds 2,600 tokens, the oldest complete
  user/assistant turns are removed first. The latest request and newest
  available history are preserved.
- If the system prompt and current request alone exceed the budget, the
  application raises an explicit request-too-large error rather than silently
  dropping required content.
- LLM call logs include the estimated prompt size and the numbers of history
  messages retained and dropped. Ollama's `prompt_eval_count` and
  `eval_count` remain the actual usage measurements.

Ollama does not provide an exact preflight token count through the chat API used
by this application. The preflight estimate therefore uses UTF-8 bytes divided
by three, plus a small per-message/template allowance. The original 14-call
baseline had a mean of 4.06 input characters per reported token (range
3.82–4.20); the more conservative byte-based estimate intentionally
overestimates typical English prompts. It is a budget heuristic, not a
replacement for Ollama's measured counts.

The existing output limit remains 128 tokens (256 for the single repair
attempt). It was not reduced: a smaller cap could truncate valid structured
responses, and the measurements do not show that generation is regularly
reaching the current cap.

## Measured comparison

The fixed prompt evaluation uses seven cases and `gemma:2b`, once per case and
prompt version. The baseline was captured before the changes; the optimized
run used the same cases and model. These are small, preliminary samples.

| Runtime prompt | Baseline mean input | Optimized mean input | Input change | Baseline mean output | Optimized mean output |
| --- | ---: | ---: | ---: | ---: | ---: |
| v2 | 775 tokens | 737.9 tokens | -4.8% | 58.1 tokens | 60 tokens |
| v1 (comparison only) | 792 tokens | 754.9 tokens | -4.7% | 42 tokens | 29 tokens |

For v2, schema validity stayed at 100%, action accuracy at 57.14%, and argument
match rate at 71.43% in both runs. Output-token use rose by 3.3% in this small
sample; the response limit was left unchanged. One run per case is not enough
to establish statistical significance.

A separate synthetic long-history check used the same current question and
eight 2,000-character history messages. Before budgeting, Ollama reported
2,634 input tokens across 10 messages. The optimized prompt retained the
newest user/assistant pair (four messages total including system and current
request) and used 1,193 input tokens, a 54.7% reduction. This check measured
input size only; it is not a task-quality result.

The structured log records both preflight estimates and actual Ollama usage.
To repeat the fixed-case comparison and save its raw events to a separate file:

```bash
SERVICEMATE_LOG_PATH=/tmp/servicemate-token-evaluation.jsonl \
  python -m backend.prompt_eval
```

The command also writes the regular prompt-quality report to
`reports/prompt_comparison.json`; preserve or copy that report before running
if it contains evidence you need to keep.

## Other approaches and tradeoffs

1. **Summarize older turns.** A rolling summary can retain names, dates, and
   preferences while using fewer tokens than raw history. It adds a second
   model operation, can omit or distort facts, and needs tests for correction
   and forgetting. Consider only after measuring failures caused by dropping
   older turns.
2. **Retrieve relevant memories and history.** Search a small store for facts
   relevant to the current request instead of sending every preference and
   turn. This reduces context for long sessions but requires relevance and
   privacy controls. Current saved preferences are already small, so a
   retrieval layer is not justified yet.
3. **Tune the budget using model-specific tokenization.** A tokenizer
   compatible with the exact Ollama model would improve preflight accuracy.
   The current estimator is deliberately conservative; changing it should be
   based on comparisons with logged `prompt_eval_count`, including multilingual
   inputs.
4. **Reduce the completion limit.** This may reduce the maximum generated
   length, but an overly low limit can truncate JSON or customer replies. Keep
   the current limit unless repeated logs show that a lower cap remains safely
   above valid response lengths.
5. **Use a smaller model or shorter system prompt.** A smaller model can
   improve latency and compute cost but may lower task accuracy. The system
   prompt contains validated booking, memory, and output-contract rules; do not
   remove these solely to save tokens. Compare the same task cases and state
   assertions before adopting either change.

## How to evaluate future changes

Use the same model, fixed cases, prompt version, and Ollama settings before
and after a change. Compare actual input and output tokens, schema validity,
action accuracy, argument match, latency, and failures. Include a long
conversation with facts at both recent and older turns; verify which facts
remain available after trimming. Repeat each case several times when
comparing quality, and report the sample count alongside averages.
