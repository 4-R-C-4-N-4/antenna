**SHIP after fixes**

Control blur cancels both pointer and Space holds. Release timestamps work when the release handler runs first, but the same 4,999 ms release still advances the question if the timer callback runs first. The timestamp regression test covers only the release-first order. [receiver.html](/home/ivy/Work/antenna/src/antenna/web/receiver.html:408) · [test_receiver_demo.py](/home/ivy/Work/antenna/tests/test_receiver_demo.py:355)

Verified in memory. The Playwright tests were not run.