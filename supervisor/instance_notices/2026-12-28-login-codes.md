Title: Logins that want a one-time code

A service that wants a one-time code, by e-mail, by text message or from an authenticator app, can now be used with
`secret_login`, for cloud devices too. Before, only a user name and a password could be sent.

In `login`, put `{{code}}` where the code goes. Add `code`, the request that has the service send it, for example
`{"url": "https://api.example.com/code/send", "form": {"email": "{{username}}"}, "ok": {"path": "code", "values": [200]}}`;
leave it out for an authenticator app. `before` is a list of requests that prepare the sign-in, such as one that signs a
random text (`{{nonce}}`). `code` and `before` take `keep`, `{name: path}`, to use a value of their answer in the
requests after them. The password may be left out if the service does not want it with the code.

The operator approves the changed recipe in your Settings › Keys, and the code is sent when they save. They type it there.
You never see it: never ask for it in chat. When the session ends you cannot start a new one: `secret_list` says the
login needs a code, and you tell the operator that it waits there. Give `expired` when the service has its own sign for an
ended session: with a code, that rule then counts alone, and a 401 for another reason costs the operator nothing.

If a login of yours failed because the service asked for a second step or a code, correct its recipe now.
