"""单个模型请求循环内的消息视图：前缀冻结、上下文变化只追加，仅在压缩时重建前缀。

PydanticAI 每次请求都会按自身历史重新生成完整消息；这里记录冻结的前缀、追加的
上下文更新（以其插入时的历史长度为锚点）和压缩摘要，使相邻两次压缩之间发出的
消息序列只追加、不改写，便于供应商复用前缀缓存。
"""
from __future__ import annotations

import copy


class RequestTimeline:
    def __init__(self):
        self.head = None
        self.view = None
        self.updates = []
        self.summary = None
        self.cut = 0

    @property
    def established(self) -> bool:
        return self.head is not None

    @staticmethod
    def split(messages):
        """前缀为首条 user 消息及之前的 system 消息；没有 user 消息时只取开头的 system 消息。"""
        for index, message in enumerate(messages):
            if message.get('role') == 'user':
                return messages[:index + 1], messages[index + 1:]
            if message.get('role') != 'system':
                return messages[:index], messages[index:]
        return list(messages), []

    def establish(self, head, view, *, summary=None, cut=0):
        """建立或重建前缀；重建后旧的上下文更新已并入新前缀，全部清空。"""
        self.head = copy.deepcopy(head)
        self.view = copy.deepcopy(view)
        self.summary = copy.deepcopy(summary)
        self.cut = cut
        self.updates = []

    def append_update(self, anchor: int, message: dict, view):
        self.updates.append((anchor, copy.deepcopy(message)))
        self.view = copy.deepcopy(view)

    def render(self, tail, *, summarized=True):
        """按冻结前缀、摘要、历史与锚定的上下文更新生成请求消息。

        summarized=False 时返回未压缩的完整视图，供审计和中断恢复使用。
        """
        start = self.cut if summarized else 0
        messages = copy.deepcopy(self.head)
        if summarized and self.summary is not None:
            messages.append(copy.deepcopy(self.summary))
        for position in range(start, len(tail)):
            messages.extend(copy.deepcopy(message) for anchor, message in self.updates if anchor == position)
            messages.append(copy.deepcopy(tail[position]))
        messages.extend(copy.deepcopy(message) for anchor, message in self.updates if anchor >= len(tail))
        return messages
