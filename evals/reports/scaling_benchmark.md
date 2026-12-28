# What changes when the warehouse grows

Measured 2026-12-28 on AMD64 Family 25 Model 116 Stepping 1, AuthenticAMD (12 threads), CPU only. Both demo warehouses, surrounded by generated tables of other departments with twelve declared columns each. The questions are the 30 answerable ones of the schema-linking benchmark.

| Tables per organization | 9 and 10 | 100 | 500 |
|---|---:|---:|---:|
| Catalog entries the widest of these roles searches | 81 | 1,259 | 6,459 |
| Load and check both files, once | 0.2 s | 0.2 s | 0.3 s |
| Guard, one statement | 14 ms | 14 ms | 16 ms |
| Offline default: index, once | 0.0 s | 0.1 s | 0.7 s |
| Offline default: link one question | 20 ms | 29 ms | 106 ms |
| Offline default: Recall@5 of the ranking | 36.7% | 23.3% | 16.7% |
| Offline default: right metric in the prompt | 9 of 15 | 8 of 15 | 7 of 15 |
| Offline default: right table or column in the prompt | 13 of 15 | 8 of 15 | 6 of 15 |
| Offline default: RBAC leaks | 0.0% | 0.0% | 0.0% |
| BGE + cross-encoder: index, once | 1.7 s | 4.4 s | 19.7 s |
| BGE + cross-encoder: link one question | 124 ms | 124 ms | 191 ms |
| BGE + cross-encoder: Recall@5 of the ranking | 73.3% | 43.3% | 26.7% |
| BGE + cross-encoder: right metric in the prompt | 12 of 15 | 12 of 15 | 12 of 15 |
| BGE + cross-encoder: right table or column in the prompt | 15 of 15 | 11 of 15 | 8 of 15 |
| BGE + cross-encoder: RBAC leaks | 0.0% | 0.0% | 0.0% |
| The whole schema as a prompt, tokens | 815 | 6,617 | 32,170 |
| The whole schema as a prompt, per 1,000 questions | $3.26 | $26.47 | $128.68 |
| The linked definitions as a prompt, tokens | 3,933 | 3,968 | 4,072 |
| The linked definitions as a prompt, per 1,000 questions | $15.73 | $15.87 | $16.29 |

Tokens are characters divided by 3.6; the price is that of `claude-opus-5-6` for input ($4.00 per million), before any prompt caching. No model was called.

The smallest size is faster here than in `schema_linking_benchmark.md`, which was measured before the vector scan was rewritten. The rankings are the same.
