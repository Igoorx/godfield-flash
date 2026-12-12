from __future__ import annotations
from typing import TYPE_CHECKING, Literal, Optional
if TYPE_CHECKING:
    from server import Server
    from modules.room import Room
    from modules.player import Player
from helpers.xmlbuilder import XMLBuilder
from modules.item import Item
from modules.commandPiece import CommandPiece
from modules.attackData import AttackData
from modules.assistant import Assistant

import random
from queue import Empty, Queue

__all__ = ("TurnHandler",)


class TurnHandler:
    room: Room
    server: Server
    currentAttack: Optional[AttackData]
    attackQueue: Queue[AttackData]
    attacker: Player
    dyingAttacker: Optional[Player]
    pendingAction: Optional[Literal["ATTACK", "DEFENSE", "BUY"]]

    __slots__ = tuple(__annotations__)

    def __init__(self, room: Room):
        self.room = room
        self.server = room.server
        self.attackQueue = Queue()
        self.new()

    def new(self, attacker: Optional[Player] = None):
        assert self.attackQueue.empty(), "Attempt to start a new turn while we have unresolved attacks!"
        self.currentAttack = None
        self.attacker = attacker # type: ignore
        self.dyingAttacker = None
        self.pendingAction = "ATTACK" if attacker is not None else None

    def getPendingDecision(self) -> Optional[tuple[Literal["ATTACK", "DEFENSE", "BUY"], Player]]:
        if not self.room.playing or self.room.ended:
            return None

        action = self.pendingAction
        atkData = self.currentAttack
        if atkData is None:
            if action is None:
                return None
            assert action == "ATTACK", f"{action} pending without an active attack"
            assert not self.attacker.dead, "Attack pending with a dead attacker"
            return action, self.attacker

        assert action in ("DEFENSE", "BUY"), "Active attack has no defense or Buy response pending"
        assert not atkData.defender.dead, f"{action} pending with a dead defender"
        return action, atkData.defender if action == "DEFENSE" else atkData.attacker

    def handlePendingBotAction(self) -> bool:
        decision = self.getPendingDecision()
        if decision is None:
            return False

        action, player = decision
        ai = player.aiProcessor
        if ai is None:
            return False

        if action == "ATTACK":
            self.attackerCommand(player, *ai.onAttackTurn())
        elif action == "DEFENSE":
            return self.defenderCommand(player, ai.onDefenseTurn())
        elif action == "BUY":
            atkData = self.currentAttack
            assert atkData is not None and atkData.decidedPiece is not None
            self.playerBuyResponse(player, ai.getBuyResponse(atkData.decidedPiece.item))
        else:
            raise AssertionError(f"Unhandled pending bot action: {action!r}")
        return True

    def retireCurrentAttack(self):
        self.currentAttack = None
        self.pendingAction = None

    def showDyingPiece(self, player: Player, piece: CommandPiece):
        builder = XMLBuilder("DYING")
        if player is self.dyingAttacker:
            builder.isAttacker
        piece.writeXML(builder.piece)
        self.room.broadXml(builder)

    def playerDyingAttack(self, player: Player, piece: CommandPiece):
        self.showDyingPiece(player, piece)
        player.discardPiece(piece)
        newAttack = AttackData(player, player, [piece])
        piece.illusionItem = None
        newAttack.decidedValue = piece.item.subValue
        self.queueAttack(newAttack, True)

    def playerBuyResponse(self, player: Player, response: bool):
        assert self.getPendingDecision() == ("BUY", player), "No Buy response is pending for this player"
        assert self.currentAttack is not None

        atkData = self.currentAttack
        assert atkData.pieceList and atkData.pieceList[0].item.attackKind == "BUY"
        assert atkData.decidedPiece is not None

        decidedItem = atkData.decidedPiece.item
        assert atkData.defender.hasOwnedPiece(atkData.decidedPiece), f"\"{atkData.defender.name}\" doesn't have decided item \"{decidedItem.id}\""

        print("Buy response: ", decidedItem, player, response)

        builder = XMLBuilder("BUY")

        if response and atkData.attacker.yen >= decidedItem.price:
            builder.doBuy
            atkData.defender.discardPiece(atkData.decidedPiece)
            atkData.defender.increaseYen(decidedItem.price)
            atkData.attacker.dealItem(decidedItem.id, True)
            atkData.attacker.decreaseYen(decidedItem.price)

        self.room.broadXml(builder)
        self.retireCurrentAttack()

    def convertPiecesToOwnedPieces(self, player: Player, pieceList: list[CommandPiece]):
        available = player.magics.copy()
        for idx in range(len(pieceList)):
            piece = pieceList[idx]
            if piece.isAbility:
                assert piece.item.id in available, "No unused learned copy of this miracle"
                available.remove(piece.item.id)
                continue
            if piece.item.type == "FIXED":
                continue
            ownedPiece = player.getOwnedPiece(piece, pieceList)
            if ownedPiece is None:
                print(idx)
                print(pieceList)
                print([str(id(p)) for p in pieceList])
                print(player.pieces)
                print([str(id(p)) for p in player.pieces])
                assert False, f"\"{player.name}\" tried to use a item he doesn't have!"
            pieceList[idx] = ownedPiece

    def getMagicFreeIndices(self, pieceList: list[CommandPiece]) -> set[int]:
        return {
            idx - 1
            for idx in range(1, len(pieceList))
            if pieceList[idx].item.attackExtra == "MAGIC_FREE"
            and pieceList[idx - 1].item.type == "MAGIC"
        }

    def validateAttack(self, atkData: AttackData, magicFreeIndices: set[int]):
        pieces = atkData.pieceList
        player = atkData.attacker
        kind = pieces[0].item.attackKind
        exchange = atkData.decidedExchange
        if kind == "EXCHANGE":
            assert exchange is not None and exchange.keys() == {"HP", "MP", "YEN"}
            assert all(0 <= value <= 99 for value in exchange.values()), "Invalid Exchange allocation"
            assert sum(exchange.values()) == player.hp + player.mp + player.yen, "Exchange changed total power"
        else:
            assert exchange is None, "Power values supplied for a non-Exchange attack"

        if kind in ("DISCARD", "SELL", "ADD_ITEM"):
            assert len(pieces) > 1 if kind == "DISCARD" else len(pieces) == 2
            assert all(not p.isAbility and player.hasOwnedPiece(p) for p in pieces[1:]), "Action used an ability or unowned card"
            return

        if kind == "DO_NOTHING":
            assert not player.handFull(), "Tried to pray with a full hand"
            assert not any(item.type == "WEAPON" for item in player.getItems()), "Tried to pray with a weapon"

        remainingMP = player.mp
        for idx, piece in enumerate(pieces):
            item = piece.item
            assert atkData.isValidAttackItem(item, idx == 0, idx - 1 in magicFreeIndices), f"Invalid attack item: {item}"
            if item.type == "MAGIC" and idx not in magicFreeIndices:
                remainingMP -= item.subValue
                assert remainingMP >= 0, "Not enough MP for attack"

    def queueAttack(self, atkData: AttackData, forced = False):
        # TODO: Maybe divide attack handing in different classes, like CommandChain, AttackCommand, Attribute and etc...
        assert forced or len(atkData.pieceList) > 0
        assert forced or not atkData.attacker.dead, f"\"{atkData.attacker.name}\" is dead but tried to attack!"
        assert forced or not atkData.defender.dead, f"\"{atkData.defender.name}\" attacked but is dead!"

        print(f"QueueAttack: pieceList={atkData.pieceList}")

        if not forced:
            self.convertPiecesToOwnedPieces(atkData.attacker, atkData.pieceList)

        magicFreeIndices = self.getMagicFreeIndices(atkData.pieceList)

        if not forced:
            self.validateAttack(atkData, magicFreeIndices)

            if "FOG" in atkData.attacker.harms and atkData.attacker != atkData.defender:
                getRandomAlive = self.room.getRandomAliveEnemy if atkData.attacker.isEnemy(atkData.defender) else self.room.getRandomAliveAlly
                atkData.defender = getRandomAlive(atkData.attacker)
                print(f"Attack target changed to: {atkData.defender}")

        massiveAttack = False
        magicalPiece: Optional[CommandPiece] = None

        for idx, piece in enumerate(atkData.pieceList):
            item = piece.item
            isMagicFree = idx in magicFreeIndices
            waivesPreviousMPCost = idx - 1 in magicFreeIndices

            if item.attackKind == "DO_NOTHING":
                atkData.isAction = True
                atkData.attacker.deal += 1
                break
            elif item.attackKind == "DISCARD":
                atkData.isAction = True
                break
            elif not forced:
                if piece.isAbility:
                    atkData.attacker.useMagic(item, isMagicFree)
                else:
                    atkData.attacker.usePiece(piece, isMagicFree)
                atkData.attacker.deal += 1

            if item.type == "MAGIC" and magicalPiece is not None and not isMagicFree:
                magicalPiece.costMP = atkData.attacker.mp
                atkData.damage = atkData.attacker.mp * 2

            if waivesPreviousMPCost:
                continue

            if item.attackKind == "EXCHANGE":
                atkData.isAction = True
                break
            elif item.attackKind == "SELL":
                if atkData.assistantType is None:
                    atkData.attacker.discardPiece(atkData.pieceList[1])
                atkData.decidedValue = atkData.pieceList[1].item.price
                break
            elif item.attackKind in ("BUY", "REMOVE_ITEMS", "REMOVE_ABILITIES", "ADD_ITEM"):
                break

            if item.attackKind == "MYSTERY":
                atkData.isAction = True
                atkData.decidedMystery = random.choice(Assistant.VALID_TYPES)

                if atkData.decidedMystery == "MARS":
                    for player in self.room.players:
                        player.disease = "FEVER"
                elif atkData.decidedMystery == "MERCURY":
                    for player in self.room.players:
                        player.addHarm("FOG")
                elif atkData.decidedMystery == "JUPITER":
                    for player in self.room.players:
                        player.addHarm("ILLUSION")
                elif atkData.decidedMystery == "SATURN":
                    for player in self.room.players:
                        player.hp = 1
                elif atkData.decidedMystery == "URANUS":
                    atkData.isAction = False
                    atkData.defender = self.room.getRandomAlive()
                    atkData.damage = 60
                    atkData.attribute = "LIGHT"
                elif atkData.decidedMystery == "PLUTO":
                    massiveAttack = True
                    atkData.isAction = False
                    atkData.chance = 75
                    atkData.damage = 30
                    atkData.attribute = "DARK"
                elif atkData.decidedMystery == "NEPTUNE":
                    atkData.attacker.increaseHP(60)
                elif atkData.decidedMystery == "VENUS":
                    for player in self.room.players:
                        player.yen = 99
                elif atkData.decidedMystery == "EARTH":
                    everyoneItemCount: dict[Player, int] = {}
                    everyoneItemList: list[Item] = []
                    for player in self.room.players:
                        everyoneItemCount[player] = len(player.pieces)
                        everyoneItemList += list(player.getItems())
                        player.pieces = list()
                    for player, itemCount in everyoneItemCount.items():
                        while len(player.pieces) < itemCount:
                            itemIdx = random.randrange(0, len(everyoneItemList))
                            player.pieces.append(CommandPiece(everyoneItemList[itemIdx]))
                            del everyoneItemList[itemIdx]
                elif atkData.decidedMystery == "MOON":
                    for player in self.room.players:
                        player.assistant = Assistant.createRandom(player)
                break
            elif item.attackKind == "SET_ASSISTANT":
                if self.room.forceNextAssistant is not None:
                    atkData.decidedAssistant = self.room.forceNextAssistant
                    self.room.forceNextAssistant = None
                else:
                    atkData.decidedAssistant = random.choice(Assistant.VALID_TYPES)
                continue
            elif item.attackKind == "INCREASE_OR_DECREASE_HP":
                atkData.decidedHP = 10 if random.randrange(0, 2) == 1 else -10
                break

            if item.attackExtra in ("INCREASE_ATK", "ADD_ATTRIBUTE"):
                if atkData.damage == -1:
                    atkData.damage = 0
                atkData.damage += item.getAtk()
            elif item.attackExtra == "DOUBLE_ATK":
                assert atkData.attribute is not None
                assert atkData.damage >= 0 and len(atkData.pieceList) > 1, "Tried to use DOUBLE_ATK alone"
                atkData.damage = min(9999, atkData.damage * 2)
            elif item.attackExtra == "WIDE_ATK":
                assert atkData.attribute is not None
                assert atkData.damage >= 0 and len(atkData.pieceList) > 1, "Tried to use WIDE_ATK alone"
                massiveAttack = True
                atkData.chance = 100
                atkData.attribute = ""
            elif item.attackExtra == "MAGICAL":
                if atkData.assistantType is None:
                    magicalPiece = piece
                    magicalPiece.costMP = atkData.attacker.mp
                    atkData.damage = atkData.attacker.mp * 2
                else:
                    piece.costMP = 100
                    atkData.damage = 200
                atkData.extra.append(item.attackExtra)
            elif item.attackExtra and item.attackExtra != "PESTLE":
                atkData.extra.append(item.attackExtra)

            if item.attackKind == "ATK":
                attack = item.getAtk()

                if atkData.decidedValue is not None:
                    assert item.attackExtra == "DYING_ATTACK" or atkData.isCounter
                    attack = atkData.decidedValue

                if item.hitRate > 0 and not massiveAttack:
                    massiveAttack = True
                    atkData.chance = item.hitRate
                    print(f"Massive attack, chance: {atkData.chance}")

                if atkData.damage == -1:
                    atkData.damage = attack

            if atkData.attribute is None or atkData.attribute == "LIGHT" or item.attackExtra == "ADD_ATTRIBUTE":
                atkData.attribute = item.attribute
            elif atkData.attribute != item.attribute and item.attribute != "LIGHT":
                atkData.attribute = ""

        if magicalPiece is not None:
            atkData.attacker.mp = 0

        pestle = atkData.pieceList[0].item.attackExtra == "PESTLE"
        if pestle and not massiveAttack:
            for player in self.room.players:
                if not player.dead and player.getOwnedPieceById(Item.MORTAR_ID) is not None:
                    atkData.defender = player
                    break
            else:
                atkData.defender = self.room.getRandomAlive()

        if massiveAttack:
            assert not atkData.isAction and atkData.chance > 0
            print(f"New Massive Attack: {atkData}, {atkData.pieceList}")
            _atkData = None
            for player in self.room.players:
                if player.dead:
                    continue
                if not player.isEnemy(atkData.attacker):
                    continue
                _atkData = atkData.clone()
                _atkData.defender = player
                self.attackQueue.put(_atkData)
            if _atkData is None:
                print("No alive enemy was found, massive attack wasn't executed.")
                return
            _atkData.isLast = True
        else:
            if atkData.isAction:
                if atkData.defender != atkData.attacker:
                    print("Attack target changed to attacker due to it being an action.")
                atkData.defender = atkData.attacker
            elif "TO_ENEMY" in atkData.extra and self.room.areEnemiesAlive(atkData.attacker):
                print("Attack target changed to random enemy due to attackExtra.")
                atkData.defender = self.room.getRandomAliveEnemy(atkData.attacker)
            print(f"New Attack: {atkData}, {atkData.pieceList}")
            atkData.isLast = True
            self.attackQueue.put(atkData)

    def doAttack(self, atkData: Optional[AttackData] = None) -> bool:
        assert self.currentAttack is None, "Attempted to process an attack while another attack is active"
        if atkData is None:
            try:
                atkData = self.attackQueue.get_nowait()
            except Empty:
                return True

        if atkData.defender.dead:
            assert atkData.chance != 0 or atkData.isCounter or atkData.assistantType, (
                f"Dead being attacked! ({atkData}, Piece={atkData.pieceList})"
            )
            self.retireCurrentAttack()
            print("Attack skipped because defender is dead.")
            return True

        print(f"Current Attack: {atkData}")

        self.currentAttack = atkData
        self.pendingAction = None

        missed = False if "DARK_CLOUD" in atkData.defender.harms else 0 < atkData.chance < random.randrange(1, 100 + 1)

        if atkData.pieceList[0].item.attackExtra == "PESTLE":
            atkData.mortar = atkData.defender.getOwnedPieceById(Item.MORTAR_ID)
            if atkData.mortar is not None:
                atkData.damage = min(9999, atkData.damage * 10)

        # The Flash client finishes self-targeted attacks and Mortar hits without a defense turn.
        needsDefense = not missed and atkData.attacker != atkData.defender and atkData.mortar is None
        if not missed and not needsDefense:
            if atkData.mortar is not None:
                atkData.defender.discardPiece(atkData.mortar)
            self.inflictDamage(atkData)

        # We need to build the XML for every user because of the MYSTERY "EARTH"...
        # TODO: maybe this could be improved if we could somehow copy the XMLBuilder
        for user in self.room.users:
            builder = XMLBuilder("COMMAND")
            for piece in atkData.pieceList:
                piece.writeXML(builder.piece)
            if missed:
                builder.isMiss
            if atkData.decidedValue is not None:
                builder.decidedValue(str(atkData.decidedValue))
            if atkData.mortar is not None:
                atkData.mortar.writeXML(builder.mortar)
            if atkData.decidedMystery is not None:
                builder.mystery(atkData.decidedMystery)
                if atkData.decidedMystery == "EARTH" and user.player is not None:
                    bResult = builder.mysteryResult
                    for piece in user.player.pieces:
                        bResult.item(str(piece.item.id))
                elif atkData.decidedMystery == "MOON":
                    bResult = builder.mysteryResult
                    for player in self.room.players:
                        assert player.assistant is not None
                        bPlayer = bResult.player
                        bPlayer.name(player.name)
                        bPlayer.assistantType(player.assistant.type)
            if atkData.pieceList[0].item.attackKind == "EXCHANGE" and atkData.decidedExchange is not None:
                builder.power(key="HP")(str(atkData.decidedExchange["HP"]))
                builder.power(key="MP")(str(atkData.decidedExchange["MP"]))
                builder.power(key="YEN")(str(atkData.decidedExchange["YEN"]))
            if atkData.assistantType is not None:
                builder.assistantType(atkData.assistantType)
            builder.commander.name(atkData.attacker.name)
            if not atkData.isAction:
                builder.target.name(atkData.defender.name)
            if atkData.decidedHP is not None:
                builder.commandChain.hp(str(atkData.decidedHP))
            if atkData.decidedAssistant is not None:
                builder.commandChain.assistantType(atkData.decidedAssistant) # Reset Attack order every 7 ou 5 innings (before send start inning)? or after summom?
            if atkData.attacker == atkData.defender and atkData.decidedPiece is not None:
                atkData.decidedPiece.writeXML(builder.commandChain.piece)
            user.sendXml(builder)

        if needsDefense:
            self.pendingAction = "DEFENSE"
            return self.handlePendingBotAction()
        if missed:
            print("Attack missed!")

        self.retireCurrentAttack()

        return True

    def inflictDamage(self, atkData: AttackData) -> bool:
        assert self.currentAttack is not None

        hasDamaged = atkData.damage > 0
        chain = False
        print(f"InflictDamage: {atkData}")

        for piece in atkData.pieceList:
            item = piece.item
            if item.attackKind == "DISCARD":
                assert atkData.attacker == atkData.defender
                for discardPiece in atkData.pieceList[1:]:
                    if discardPiece.item.attackExtra == "MORTAR":
                        continue
                    atkData.attacker.discardPiece(discardPiece)
                break
            elif item.attackKind == "EXCHANGE":
                assert atkData.attacker == atkData.defender
                assert atkData.decidedExchange is not None
                atkData.attacker.hp = atkData.decidedExchange["HP"]
                atkData.attacker.mp = atkData.decidedExchange["MP"]
                atkData.attacker.yen = atkData.decidedExchange["YEN"]
                break
            elif item.attackKind == "SELL":
                assert len(atkData.pieceList) == 2
                sellItem = atkData.pieceList[1].item
                print("Force buy:", sellItem)
                atkData.defender.decreaseYen(sellItem.price)
                atkData.defender.dealItem(sellItem.id, True)
                atkData.attacker.increaseYen(sellItem.price)
                break
            elif item.attackKind == "ADD_ITEM":
                assert len(atkData.pieceList) == 2
                addItem = atkData.pieceList[1].item
                print("Force deal item:", addItem)
                atkData.defender.dealItem(addItem.id, True)
                break

            elif item.attackKind == "BUY":
                chain = True
                self.currentAttack.decidedPiece = atkData.decidedPiece = atkData.defender.getRandomPiece()
                print(f"Decided item for \"{atkData.defender.name}\": {atkData.decidedPiece}")
                break
            elif item.attackKind == "REMOVE_ITEMS":  # Sweep away 1 item
                chain = True
                self.currentAttack.decidedPiece = atkData.decidedPiece = atkData.defender.getRandomPiece()
                print(f"Decided item for \"{atkData.defender.name}\": {atkData.decidedPiece}")
                if atkData.decidedPiece is not None:
                    atkData.defender.discardPiece(atkData.decidedPiece)
                break
            elif item.attackKind == "REMOVE_ABILITIES": # Forget 1 miracle
                chain = True
                self.currentAttack.decidedPiece = atkData.decidedPiece = atkData.defender.forgetRandomMagic()
                print(f"Decided item for \"{atkData.defender.name}\": {atkData.decidedPiece}")
                if atkData.decidedPiece is not None:
                    itemId = atkData.decidedPiece.item.id
                    for player in self.room.players:
                        if player in [atkData.defender, atkData.attacker]:
                            continue
                        if player.aiProcessor is not None:
                            player.aiProcessor.notifyMagicDiscard(atkData.defender, itemId)
                break

            if item.attackKind == "INCREASE_HP":
                atkData.defender.increaseHP(item.value)
            elif item.attackKind == "INCREASE_MP":
                if atkData.decidedValue is not None:
                    assert atkData.isCounter
                    atkData.attacker.increaseMP(atkData.decidedValue)
                else:
                    atkData.defender.increaseMP(item.value)
                if item.isAtkHarm():
                    atkData.defender.addHarm(item.attackExtra)
            elif item.attackKind == "INCREASE_YEN":
                atkData.defender.increaseYen(item.value)
            elif item.attackKind == "ABSORB_YEN":
                if atkData.decidedValue is not None:
                    assert atkData.isCounter
                    atkData.attacker.increaseYen(atkData.decidedValue)
                    atkData.defender.decreaseYen(atkData.decidedValue)
                else:
                    atkData.attacker.increaseYen(item.value)
                    atkData.defender.decreaseYen(item.value)
            elif item.attackKind == "SCATTER_YEN":
                for player in self.room.players:
                    player.increaseYen(item.value)
            elif item.attackKind == "SET_ASSISTANT":
                assert atkData.decidedAssistant is not None
                atkData.defender.assistant = Assistant(atkData.defender, atkData.decidedAssistant)
            elif item.attackKind == "INCREASE_OR_DECREASE_HP":
                assert atkData.decidedHP is not None
                if atkData.decidedHP < 0:
                    atkData.defender.takeDamage(atkData.decidedHP * -1)
                else:
                    atkData.defender.increaseHP(atkData.decidedHP)
            elif item.attackKind == "REMOVE_ALL_HARMS":
                atkData.defender.removeAllHarms()
            elif item.attackKind == "REMOVE_LOWER_HARMS":
                atkData.defender.removeAllHarms(True)
            elif item.attackKind == "ADD_HARM":
                atkData.defender.addHarm(item.attackExtra)
            elif hasDamaged:
                if item.isAtkHarm():
                    atkData.defender.addHarm(item.attackExtra)

        if hasDamaged:
            atkData.defender.takeDamage(atkData.damage)
            if "ABSORB_HP" in atkData.extra:
                atkData.attacker.increaseHP(atkData.damage)
            if "DAMAGE_TO_SELF" in atkData.extra:
                atkData.attacker.takeDamage(atkData.damage)
            if atkData.attribute == "DARK":
                atkData.defender.hp = 0
                atkData.defender.assistant = None

        if atkData.attacker is not atkData.defender and atkData.attacker.hp == 0 and not atkData.attacker.dead:
            self.dyingAttacker = atkData.attacker

        return chain

    def attackerCommand(self, player: Player, pieceList: list[CommandPiece], target: Player, decidedExchange: Optional[dict[str, int]] = None):
        assert self.getPendingDecision() == ("ATTACK", player), "No attack is pending for this player"
        assert self.attackQueue.empty(), "Attack started with queued attacks remaining"

        print("New Attacker Command!")
        print(f"Used: {pieceList}")

        newAttack = AttackData(player, target, pieceList)
        newAttack.decidedExchange = decidedExchange
        self.queueAttack(newAttack)
        self.pendingAction = None

    def validateDefense(self, player: Player, atkData: AttackData, pieceList: list[CommandPiece], magicFreeIndices: set[int]) -> tuple[Optional[str], list[CommandPiece]]:
        redirect: Optional[str] = None
        defenseAttr: Optional[str] = None
        ordinaryDefenses: list[CommandPiece] = []

        remainingMP = player.mp
        isAttack = atkData.isResolvedAsAtk()

        for idx, piece in enumerate(pieceList):
            item = piece.item

            if not piece.isAbility:
                assert player.hasOwnedPiece(piece), "Defender does not own this card"
            if (piece.isAbility or item.type == "MAGIC") and idx not in magicFreeIndices:
                remainingMP -= item.subValue
                assert remainingMP >= 0, "Not enough MP for defense"

            if idx - 1 in magicFreeIndices:
                continue
            if item.id == Item.REMOVE_ATTRIBUTE_ID:
                assert isAttack, "REMOVE_ATTRIBUTE used against non-ATK"
                assert atkData.attribute is not None, "REMOVE_ATTRIBUTE used against attack with no attribute"
                atkData.attribute = ""
                continue

            cardRedirect = item.getRedirectEffect(atkData.getRedirectCategory(atkData.attribute))
            if cardRedirect is not None:
                assert redirect is None and not ordinaryDefenses, "Redirect used with another defense"
                redirect = cardRedirect
                continue

            assert redirect is None, "Defense used after a redirect"
            assert item.defenseKind in ["DFS", "COUNTER"], "Invalid defense used!"
            assert isAttack, "DFS or COUNTER defense used against non-ATK"
            assert Item.checkDefense(atkData.attribute, item.attribute), (
                f"Invalid defense attribute! (Attack Attr: {atkData.attribute}, Def Attr: {item.attribute})"
            )

            ordinaryDefenses.append(piece)
            if defenseAttr is None or defenseAttr == "LIGHT":
                defenseAttr = item.attribute
            elif defenseAttr != item.attribute and item.attribute != "LIGHT":
                defenseAttr = ""

        if redirect is None and pieceList:
            assert Item.checkDefense(atkData.attribute, defenseAttr), f"Invalid defense used! (Attack Attr: {atkData.attribute}, Def Attr: {defenseAttr})"

        return redirect, ordinaryDefenses

    # TODO: Maybe divide defense handing in different classes, like CommandChain, DefenseCommand, Attribute and etc...
    def defenderCommand(self, player: Player, pieceList: list[CommandPiece]) -> bool:
        assert self.getPendingDecision() == ("DEFENSE", player), "No defense is pending for this player"
        assert self.currentAttack is not None
        assert self.currentAttack.attacker != self.currentAttack.defender
        assert self.currentAttack.mortar is None

        atkData = self.currentAttack.clone()
        if "GLORY" in player.harms:
            assert len(pieceList) <= 1, "Player with GLORY used more than one defense card"

        print("New Defender Command!")
        print("Used:", str(pieceList))

        self.convertPiecesToOwnedPieces(player, pieceList)
        print("Used (Owned):", str(pieceList))

        magicFreeIndices = self.getMagicFreeIndices(pieceList)

        redirect, ordinaryDefenses = self.validateDefense(player, atkData, pieceList, magicFreeIndices)

        self.pendingAction = None
        for idx, piece in enumerate(pieceList):
            if piece.isAbility:
                player.useMagic(piece.item, idx in magicFreeIndices)
            else:
                player.usePiece(piece, idx in magicFreeIndices)
            player.deal += 1

        self.currentAttack.attribute = atkData.attribute
        if redirect == "REFLECT":
            print("Current Attack Reflected!")
            atkData.attacker, atkData.defender = atkData.defender, atkData.attacker
        elif redirect == "FLICK":
            print("Current Attack Flicked!")
            atkData.attacker, atkData.defender = atkData.defender, self.room.getRandomAlive()
        elif redirect == "BLOCK":
            print("Current Attack Blocked!")
        if redirect in ("REFLECT", "FLICK"):
            self.currentAttack.attacker = atkData.attacker
            self.currentAttack.defender = atkData.defender

        chain = False
        if redirect is None:
            for piece in ordinaryDefenses:
                item = piece.item
                if item.defenseKind == "DFS":
                    if item.isDefHarm():
                        atkData.defender.addHarm(item.defenseExtra)
                    atkData.damage = max(0, atkData.damage - item.getDef())

            if atkData.damage > 0:
                for piece in ordinaryDefenses:
                    item = piece.item
                    if item.defenseKind != "COUNTER":
                        continue
                    print("Counter attack!")
                    target = atkData.attacker if item.attackKind != "INCREASE_MP" else atkData.defender
                    newAttack = AttackData(atkData.defender, target, [piece])
                    piece.illusionItem = None
                    if item.id in [Item.FIRE_COUNTER_ID, Item.ABSORB_YEN_COUNTER_ID]:
                        newAttack.decidedValue = atkData.damage
                    elif item.id in [Item.SOIL_COUNTER_ID, Item.INCREASE_MP_COUNTER_ID]:
                        newAttack.decidedValue = atkData.damage * 2
                    newAttack.isCounter = True
                    self.queueAttack(newAttack, True)

            chain = self.inflictDamage(atkData)

        builder = XMLBuilder("COMMAND")

        for player in self.room.players:
            if player in [atkData.defender, atkData.attacker]:
                continue
            if player.aiProcessor is not None:
                player.aiProcessor.notifyAttack(atkData, pieceList, redirect is not None)

        if redirect != "REFLECT" and atkData.decidedPiece is not None:
            atkData.decidedPiece.writeXML(builder.commandChain.piece)
        elif not chain:
            for piece in pieceList:
                piece.writeXML(builder.piece)

        if redirect in ("REFLECT", "FLICK"):
            builder.target.name(str(atkData.defender.name))

        if atkData.decidedValue is not None:
            builder.decidedValue(str(atkData.decidedValue))

        self.room.broadXml(builder)

        if redirect in ("REFLECT", "FLICK") and not atkData.defender.dead:
            if atkData.attacker == atkData.defender:
                self.inflictDamage(atkData)
            else:
                self.pendingAction = "DEFENSE"
                return self.handlePendingBotAction()
        elif redirect is None and atkData.pieceList[0].item.attackKind == "BUY":
            if atkData.decidedPiece is not None and atkData.attacker.yen >= atkData.decidedPiece.item.price:
                self.pendingAction = "BUY"
                return self.handlePendingBotAction()

        self.retireCurrentAttack()

        return True
