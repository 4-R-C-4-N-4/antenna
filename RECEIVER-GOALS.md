# Antenna · A receiver that learns your way of holding

A companion to [GOALS.md](GOALS.md). The [receiver spec](docs/receiver-spec.md) describes the proposed build. This is the experience we're aiming for, not a report of what the instrument can do today.

## A word in mind

Imagine the word is **ocean**. You see two groups of words. Ocean is on the HI side. You don't click it, say it, or type its first letter. You hold the same button you would have held for LO. When you let go, the words regroup. Find ocean again. This time it might be on the other side.

After a short round, you get to see what the receiver made of the stream. You can walk back through the questions and see where ocean gained ground, where it lost ground, and whether the receiver had any reason to prefer it at all.

The first version should let you try that in a minute or two, even on a fresh install. A clearly marked simulator can put a signal into the bits. Turn it off and the instrument owes you an honest answer, including **“I can't distinguish these words yet.”**

## Two kinds of learning

**You practise.** Train gives you immediate feedback. You might try a different rhythm, a picture instead of a word, or notice a moment that felt right. Those notes belong to you. Keep the space playful, without turning every sitting into a test.

**The receiver practises too.** In a separate blind sitting, the machine assigns HI or LO. Afterward it can learn from the ordered bits paired with those assignments. On a later day, give it the bits alone and see whether it can tell which way you were trying to go. This is the bridge from the logs we already keep to a personal instrument.

A simple tally forgets the order of the bits. Imagine a tendency to go with the instruction early and against it late. The two could cancel in the total. Start there. Later we might look at runs, gaps between bursts, or whether neighbouring bits change together. A consistent reversal is as useful as a direct response. These are possibilities to try, not signatures we've found.

Live feedback changes when you stop. A model that learns when you like to let go could feel uncannily personal while learning nothing from the stream. That's why the two kinds of practice stay separate.

## What belongs to language

Imagine the text so far reads “the tide came …”. A local language model might already favour “in”. The interesting question is what happens when you meant **out**.

Let the language model choose useful questions. Let the personal decoder say how much the bits favour either answer. Show the language-only guess next to the result with the stream. If the stream adds nothing, the app should say exactly that, even when the sentence is beautiful.

Move from a small vocabulary to spelling one character at a time. Eventually try holding an entire message without consciously answering HI or LO. Keep that a separate experience: success at following a sequence of binary instructions wouldn't show we could skip them.

## An instrument you keep

The receiver lives on your machine. Its history should answer three questions without making you manage checkpoints:

- What did it learn from, and what has it never seen?
- Did the new version work better on later days than counting bits or keeping the previous version?
- Can I go back, or turn personalisation off altogether?

Let a new candidate quietly try its hand beside the old one. Keep the old one if the improvement doesn't travel. Show days and holds behind a result, not a level that goes up merely because you spent more time here. A tiny sequence model can earn its place the same way a two-window rule can. Fine-tuning the language model comes much later, if it adds anything over a stock model with the same receiver.

## What counts as working

1. **A working instrument:** a planted signal brings the right word forward, an inverted one works too, and a neutral decoder leaves every word where it started.
2. **Personal learning:** on new blind days, a frozen decoder predicts assigned directions better than chance and the simple tally, repeatedly, with controls intact.
3. **Communication:** sealed words rise in rank across fresh rounds, survive sham and baseline comparisons, and eventually the stream helps recover text the language model alone would have missed.

Only the first is an engineering promise. The others may never happen. A receiver that shows us the difference is worth building.
