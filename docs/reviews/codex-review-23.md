## BLOCKED

**Review 22 — resolved.** Pin qualification, blindness and exact scoring, replay and finalization, missingness, reader isolation and question-feedback reporting, and the ranked codebook with all 32 posterior masses.

**New blockers**

- A checkpoint append interrupted before its final newline can block verification and reporting for every round, including previously completed rounds. Add an R2 equivalent of §21.6’s newline-only repair for a canonical checkpoint that chains correctly. [Draft §5](/home/ivy/Work/antenna/docs/receiver-real.md:43) · [Code spec §21.6](/home/ivy/Work/antenna/docs/psychic-antenna-code-spec.md:890)
- A terminal focus loss during a hold produces `focus_lost`, which the exhaustive R2 abort schema cannot record. Define the durable abort reason and retry transition so switching windows mid-hold preserves partial samples and consumes exactly one attempt. [Draft §4](/home/ivy/Work/antenna/docs/receiver-real.md:38) · [Code spec §21.5](/home/ivy/Work/antenna/docs/psychic-antenna-code-spec.md:837)