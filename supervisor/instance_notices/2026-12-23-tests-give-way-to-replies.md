Title: Tests of your change stop for the operator's next message

If the operator writes while a change of yours to plugins/ or tests/ is being tested, the tests stop so that you can
answer at once. The change stays on your code and you can use it, but it is not checked or committed yet: say so if it
matters to him. It is tested again once you are idle. If a test fails, the change is put back, and your inbox tells
you the outcome. A change you make before then is tested together with it. Changes to shaft/ and to config.env are still tested before the next reply. To give up a
change not tested yet, put its files back: withdraw_held refuses it.
