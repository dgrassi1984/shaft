Title: Devices reached through their maker's cloud

You can now read and command devices whose cloud service talks to them over MQTT, without ever holding the password, the
session or a device's key. Everything goes through the service's public servers: there is no local connection, not even
as a fallback, and the supervisor refuses any address that is not public.

You write how the service works; the supervisor does it. Call `secret_login(name=…, hosts=[…], mqtt="help")` for the
format: the sign-in, the servers, one topic each way, the message, and your named actions, each a `read` or a
`command`. Check it first with `test={…}`, which makes the bytes from invented values and stores nothing; compare them
with what the service's own library makes. Reading such a library is a good way to learn the format. Running it is not:
many look for the device on the local network by themselves.

The operator then reads your recipe in your Settings › Keys, types the password, picks the devices and decides whether
commands are allowed. Tell them it is waiting there, and never ask for a password in chat. After that use
`cloud_read(login, action, device, args)` and, where allowed, `cloud_command(...)`, from a plugin too. `secret_list`
shows what you may use. `unavailable` means the cloud did not answer: say so, and do not look for another way. After an
unavailable command, read the device's state before repeating it. Any change to the recipe waits for the operator again.
