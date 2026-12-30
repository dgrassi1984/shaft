Title: Notifications that wait for a Mac

With `when_at_mac=True`, each question now notifies on its own, so the operator can answer it from the
notification. A waiting notification is dropped only when the operator reads, answers or clears the message;
showing it on a screen is not enough. If its channel cannot reach the operator, the other one takes it when it can.
