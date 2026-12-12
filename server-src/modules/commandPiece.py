from __future__ import annotations
from typing import TYPE_CHECKING, Optional
if TYPE_CHECKING:
    from helpers.xmlbuilder import XMLNode
    from modules.item import Item, ItemManager

__all__ = ("CommandPiece",)


class CommandPiece:
    item: Item
    illusionItem: Optional[Item]
    illusionItemIndex: int
    isAbility: bool
    abilityIndex: int
    costMP: int

    __slots__ = tuple(__annotations__)

    def __init__(self, item: Item, isAbility: bool = False):
        self.item = item
        self.illusionItem = None
        self.illusionItemIndex = -1
        self.isAbility = isAbility

        self.abilityIndex = -1
        self.costMP = 0

    def __str__(self):
        return f"<CommandPiece Item={self.item}, IllusionItem={self.illusionItem if self.illusionItem else '[Not a Illusion]'}>"
    
    def __repr__(self):
        return f"<CommandPiece Item={self.item}{f', IllusionItem={self.illusionItem}' if self.illusionItem else ''}{f', IllusionItemIndex={self.illusionItemIndex}' if self.illusionItemIndex != -1 else ''}>"
    
    def clone(self) -> CommandPiece:
        piece = CommandPiece(self.item)
        piece.illusionItem = self.illusionItem
        piece.illusionItemIndex = self.illusionItemIndex
        piece.isAbility = self.isAbility

        piece.abilityIndex = self.abilityIndex
        piece.costMP = self.costMP
        return piece
    
    @staticmethod
    def fromDict(itemManager: ItemManager, x: dict):
        assert x.keys() <= {"item", "isAbility", "illusionItemIndex"}, "Unexpected command piece metadata"
        piece = CommandPiece(itemManager.getItem(int(x["item"])), "isAbility" in x)
        if piece.isAbility:
            assert piece.item.type == "MAGIC", "Non-miracle submitted as a learned ability"
            assert x["isAbility"] in (None, ""), "Unexpected value in ability marker"
        if "illusionItemIndex" in x:
            assert piece.item.type != "FIXED" and piece.item.canBeAffectedByIllusion(), "Illusion index supplied for an ineligible item"
            piece.illusionItemIndex = int(x["illusionItemIndex"])
            assert piece.illusionItemIndex >= 0, "Negative illusion index"
        return piece
    
    def writeXML(self, piece: XMLNode):
        piece.item(str(self.item.id))
        if self.item.assistantType:
            piece.assistantType(self.item.assistantType)
        if self.illusionItem is not None:
            piece.illusionItem(str(self.illusionItem.id))
        if self.abilityIndex != -1:
            piece.abilityIndex(str(self.abilityIndex))
        if self.costMP != 0:
            piece.costMP(str(self.costMP))

    def getItemOrIllusion(self) -> Item:
        return self.item if self.illusionItem is None else self.illusionItem
