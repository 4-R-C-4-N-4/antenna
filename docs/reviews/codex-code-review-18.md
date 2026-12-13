**NOT READY**

- **A release can be scored as a completed hold.** When a Space release arrived in two chunks across the final sample deadline, the reader took bit 100 and accepted the hold with the release still pending. [round_term.py](/home/ivy/Work/antenna/src/antenna/round_term.py:58)
- **`round new` can acknowledge an undurable round.** One injected vault-directory `fsync` failure was swallowed. Creation still published the checkpoint and returned an ID, so the checkpoint can reference a vault entry that fails to survive a crash. [store.py](/home/ivy/Work/antenna/src/antenna/store.py:174) · [rounds.py](/home/ivy/Work/antenna/src/antenna/rounds.py:118)

Both reproduced with synthetic inputs. Twenty-one filesystem-free tests passed. The read-only sandbox blocked filesystem fixtures and installed terminal acceptance. No edits or private data accessed.