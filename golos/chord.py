"""The logic behind the talk key: when a set of held keys starts, ends or turns into something else."""
from __future__ import annotations

from collections.abc import Callable, Iterable


class ChordMachine:
    """Turns key states into "press" / "release" / "other" events. Knows key codes only as numbers."""

    def __init__(self, groups: list[tuple[int, ...]], modifiers: Iterable[int], scanned: Iterable[int],
                 companions: Iterable[int] = ()):
        """`groups`: one tuple of interchangeable codes per chord key. `scanned`: every code that counts as another
        key. `companions`: codes that may come along with the chord by themselves."""
        self.groups = groups
        self.vks = {vk for group in groups for vk in group}
        allowed = self.vks | set(companions)
        self._extra_modifiers = frozenset(modifiers) - allowed
        self._others = tuple(vk for vk in scanned if vk not in allowed)
        self.held = False
        self._blocked = False  # the chord came with an extra modifier: it is someone else's shortcut
        self._already_down: set[int] = set()
        self._other_sent = False

    def step(self, is_down: Callable[[int], bool]) -> list[str]:
        if not all(any(is_down(vk) for vk in group) for group in self.groups):
            self._blocked = False
            if self.held:
                self.held = False
                return ["release"]
            return []
        if self._blocked:
            return []
        if not self.held:
            if any(is_down(vk) for vk in self._extra_modifiers):
                self._blocked = True
                return []
            self.held = True
            self._other_sent = False
            # The last typed letter is often still down when the hotkey is pressed; that is not a shortcut.
            self._already_down = {vk for vk in self._others if is_down(vk)}
            return ["press"]
        if self._other_sent:
            return []
        self._already_down = {vk for vk in self._already_down if is_down(vk)}
        if any(vk not in self._already_down and is_down(vk) for vk in self._others):
            self._other_sent = True
            return ["other"]
        return []


class CancelMachine:
    """One cancel per recording. An Esc that was already down when recording began does not count."""

    def __init__(self):
        self.active = False
        self._armed = False

    def set_active(self, active: bool) -> None:
        if active != self.active:
            self.active, self._armed = active, False

    def step(self, esc_down: bool, hotkey_message: bool) -> bool:
        if not self.active:
            return False
        if hotkey_message or (esc_down and self._armed):
            self.active = False
            return True
        self._armed = self._armed or not esc_down
        return False
