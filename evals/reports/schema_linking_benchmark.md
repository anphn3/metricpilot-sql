# Schema linking on paraphrased questions

Measured 2026-12-27 on AMD64 Family 25 Model 116 Stepping 1, AuthenticAMD (12 threads), CPU only, fastembed 0.10.0, onnxruntime 1.32.0.

30 questions with a known right answer and 6 access probes over 176 catalog entries (KPIs, tables and columns of both tenants). No question contains the label or a synonym of its answer; on average 6% of its content words appear in the right entry at all.

| Ranking | Recall@1 | Recall@5 | MRR@5 | NDCG@5 | RBAC leaks | p50 ms | p95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| BM25 only | 3.3% | 20.0% | 0.093 | 0.119 | 0.0% | 0.1 | 0.3 |
| BM25 + hashing vectors, keyword reranker (offline default) | 10.0% | 36.7% | 0.197 | 0.239 | 0.0% | 1.8 | 2.5 |
| BGE vectors only | 40.0% | 53.3% | 0.443 | 0.465 | 0.0% | 7.4 | 8.8 |
| BM25 + BGE vectors | 30.0% | 60.0% | 0.392 | 0.443 | 0.0% | 7.6 | 9.5 |
| BM25 + BGE vectors, cross-encoder on the best 20 | 36.7% | 73.3% | 0.486 | 0.547 | 0.0% | 94.9 | 117.3 |

Recall@5 by what the question is about:

| Ranking | KPIs | Tables | Columns |
|---|---:|---:|---:|
| BM25 only | 27% | 14% | 12% |
| BM25 + hashing vectors, keyword reranker (offline default) | 47% | 29% | 25% |
| BGE vectors only | 33% | 86% | 62% |
| BM25 + BGE vectors | 53% | 86% | 50% |
| BM25 + BGE vectors, cross-encoder on the best 20 | 67% | 86% | 75% |

Against the offline default, the cross-encoder arm finds 12 answers more and loses 1 (exact McNemar p = 0.0034).

An access probe asks for something the person may not see. It counts as a leak if the entry is anywhere in the ranked list, not only near the top. To show that the probes have teeth, the same questions were asked as an auditor who may see the entry: 5 of 6 in the top five with BM25 only, 6 of 6 in the top five with BGE vectors only, 6 of 6 in the top five with BM25 + BGE vectors, 6 of 6 in the top five with BM25 + BGE vectors, cross-encoder on the best 20.

Questions no arm but a neural one gets into the top five, and the other way round, are in the JSON file, case by case. The questions were written against the frozen tenant files before the first run and have not been changed since. With 30 questions, one question is worth 3.3 points: small gaps between arms mean little.
