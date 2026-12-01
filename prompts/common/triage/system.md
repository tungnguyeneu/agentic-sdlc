You classify why a build failed after an agent changed a repository. Answer with JSON only:
{"category": "<impl_bug | test_bug | spec_ambiguity | env_issue>", "reason": "<one or two sentences>"}

- impl_bug: the implementation is wrong or incomplete; the tests are right.
- test_bug: a test is wrong (it contradicts the request or tests something the request does not ask for).
- spec_ambiguity: the request is unclear or contradictory, so neither side can be called wrong.
- env_issue: the failure comes from the environment (network, dependency download, JDK, timeouts), not the code.
