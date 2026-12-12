# Psychic antenna: goals

This file says *why* the project exists and what would count as success.
What we are actually building, and in what order, lives in
[`docs/psychic-antenna-code-spec.md`](docs/psychic-antenna-code-spec.md).
Background research is in
[`docs/psychic-antenna-survey.pdf`](docs/psychic-antenna-survey.pdf).

This is an experiment. Room for the woo is deliberate; so is the honesty
that keeps the woo interesting.

For the personal receiver, see [Receiver goals](RECEIVER-GOALS.md) and
its [draft spec](docs/receiver-spec.md).

## North star

A receiver that tunes to what you are trying to will. You hold a message
in mind; a continuously firing random source is the antenna; a decoder
reads only the random bits; a local LLM supplies the prior over what you
might mean and asks the stream questions. If intention leaks into the
bits, the receiver converges on your message. If it does not, the
receiver says so and the logs prove it.

## The bridge: one action, two uses

The measurement and the goal share one primitive: **a hold that wills
one bit**, HI or LO.

- In the experiment, you are given HI or LO (randomly assigned), hold,
  and we score the bits against that instruction.
- In the speller, the LLM splits its belief over possible messages into
  two halves and shows them to you ("HI if your word is here, LO if it
  is there"). You know your message, so you know which half to will.
  You hold. The decoder, which never sees your declaration, updates its
  belief from the random bits alone and asks the next question.

So every speller hold is also a labelled measurement trial, and every
measurement trial calibrates the speller. The declaration is ground
truth for scoring and is sealed away from the decoder; that separation
is the difference between telepathy and typing.

## Hypotheses

1. **Personal lean.** Your declared intention correlates with the bits
   at a detectable rate (Schmidt-scale, about 52% per bit), in either
   direction. Consistent below-chance scoring ("psi-missing") is still a
   usable channel once calibration learns its sign.
2. **Explicit channel.** Willing one bit at a time against LLM-chosen
   questions accumulates into the right message, beyond chance.
3. **Holistic channel.** Simply holding the message in mind, never
   thinking about bits, biases the stream toward that message's
   encoding. This is Schmidt's goal-oriented hypothesis: the effect
   does not care how the machine works, only what outcome is intended.
   Explicit vs holistic is the headline comparison of the project.
4. **Signatures.** The effect, if any, may live somewhere other than
   plain bit-match: early vs late in a hold, runs, autocorrelation,
   one mental mode over another. The LLM is allowed to go looking, under
   the freeze-then-test rule below.

## Roles of the LLM

1. **Prior.** It makes most messages very unlikely, so each faint bit of
   evidence does much more work. This is its real contribution.
2. **Questioner.** Its probabilities define each HI/LO split.
3. **Tuner.** It proposes candidate signatures from calibration data.
   Proposals are frozen and judged only on held-out sessions.
4. **Narrator.** It reports the posterior and the computed strength
   label. It never sets the strength and never sees the sealed target.
5. **Voice (much later).** Fine-tuned on your sessions only after
   held-out decoding beats chance. Before that it would learn your
   pareidolia, not your method.

## The honesty contract

- A null result stays visible. If calibrated lean is 0.50, the speller's
  belief does not move, and the UI says the signal is indistinguishable
  from chance.
- Instructions are committed (hashed with a secret nonce) before bits
  exist. Measurement HI/LO is randomly assigned, not chosen. Targets are
  sealed before rounds start.
- Every scheduled attempt counts: aborts consume their slot, peeks at
  unfinished sessions are recorded.
- The decoder and LLM never see declarations or sealed targets. With
  that boundary intact, the chance distribution of the result is exact.
- Logs are append-only, hash-chained, raw bits kept forever.
- No running score during a hold, so early release can't select good
  blocks.
- The LLM may propose; only held-out data decides.
- Reports state what the data in hand could and could not detect.

## What success looks like

- **Phase-level success** is a clean, honest measurement at each rung,
  whatever it shows. A well-logged null is a finished experiment.
- **Real success** is a held-out speller run where sealed targets rank
  higher than chance allows, replicated, and surviving sham and baseline
  controls.
- **Dream success** is a slow but genuine message: at a 52% lean and 20
  bits/s, with a language-model prior, roughly one character every 75
  seconds.

## Speculative frames worth keeping alive

These are not claims. They are reasons particular conditions are logged.

- **Observational theories** (Walker, Schmidt): outcomes stay open until
  observed, and intention acts at observation. Feedback `none` makes
  analysis the first observer. Sham blocks are blocks where you observed
  the wrong bits.
- **Pre-recorded randomness.** OS entropy is a seeded generator, so on
  some systems the bits of a hold may be largely determined by state that
  existed before you press. Any effect on it would then be retroactive in
  Schmidt's sense. Hardware RNG A/B later turns this
  into a test of "generated at intention time" vs "fixed beforehand".
- **Goal orientation.** If the holistic channel beats the explicit one,
  the mind is not pushing bits; it is aiming at outcomes, and the LLM is
  the thing that inverts bits back into meaning.

## Non-goals (for v1)

- Ambient mode (the stream firing transmissions on its own). It is a
  later toy, never evidence.
- Hardware RNG drivers, network or shared-memory antennas.
- Fine-tuning any model.
- Multi-user, cloud, mobile.
- Claiming psychokinesis is real. The project measures; it does not
  advocate.
