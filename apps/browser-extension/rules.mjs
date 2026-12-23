import { guardRules, submitRule } from "./core.mjs";

let queue = Promise.resolve();
function changeRules(first, last, change) {
  const next = queue.then(async () => {
    const rules = (await chrome.declarativeNetRequest.getSessionRules())
      .filter(rule => rule.id >= first && rule.id <= last);
    const addRules = change(rules);
    if (addRules === null) return;
    await chrome.declarativeNetRequest.updateSessionRules({
      removeRuleIds: rules.map(rule => rule.id), addRules,
    });
  });
  queue = next.catch(() => {});
  return next;
}

export function changeGuard(change) {
  return changeRules(1, 99, rules => {
    const before = rules[0]?.condition.tabIds ?? [];
    const after = change(before);
    return after === before ? null : guardRules(after);
  });
}

export function clearSubmitRules() {
  return changeRules(101, 299, () => []);
}

// One action at a time. Without rules, everything loads again.
export function refuseDuringAction(rules = []) {
  return changeRules(200, 299, () => rules);
}

export function changeSubmit(tab, block) {
  return changeRules(101, 199, rules => {
    const others = rules.filter(rule => !rule.condition.tabIds.includes(tab));
    if (!block) return others;
    const id = Array.from({ length: 99 }, (_, index) => index + 101)
      .find(id => !others.some(rule => rule.id === id));
    if (!id) throw new Error("Too many submit rules.");
    return [...others, submitRule(id, tab)];
  });
}
