Title: Autonomous work in thread groups

A reminder or promise made in a group's thread follows that thread's group, including when the operator moves the
thread. When you make a scheduled job for a group, link it with link_to_group using job:<plugin> and the group name
or ID. You may link other work explicitly too. The operator can choose where work belongs, and you cannot change
his choice.

A cycle sees a group's full context when a linked job has a result in your inbox, a linked reminder has fired and
is still active, or a linked promise is overdue or due within 24 hours. Other groups with live work and context
are listed so you can call group_context before working on them. A due reminder opens its thread in the group,
and read_thread includes that thread's context.

Only the operator writes or confirms group context. Links choose which context applies and grant no access.
