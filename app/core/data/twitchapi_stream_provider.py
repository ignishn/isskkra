import asyncio
import re
from typing import override

import aiohttp
from loguru import logger
from twitchAPI.chat import Chat, ChatMessage, EventData
from twitchAPI.eventsub.websocket import EventSubWebsocket
from twitchAPI.oauth import UserAuthenticationStorageHelper
from twitchAPI.object.eventsub import (
  ChannelChatMessageDeleteEvent,
  ChannelChatNotificationEvent,
  ChannelSharedChatBeginEvent,
  ChannelSharedChatEndEvent,
  ChannelSharedChatUpdateEvent,
  ChannelUpdateEvent,
  StreamOfflineEvent,
  StreamOnlineEvent,
)
from twitchAPI.twitch import Twitch
from twitchAPI.type import AuthScope, ChatEvent

from app.core.domain import EventProvider
from app.core.model import (
  EventBus,
  StreamContext,
  TwitchEvent,
)


def heal_reply_username(message: str, *usernames: str | None) -> str:
  names = [name.strip() for name in usernames if name and name.strip()]
  if not names:
    return message.lstrip()
  alt = "|".join(re.escape(name) for name in dict.fromkeys(names))
  pattern = rf"^(?:\s*@?(?:{alt})(?:[\s,:;—–-]+|$))+"
  healed = re.sub(pattern, "", message, flags=re.IGNORECASE).lstrip()
  return healed or message.lstrip()


class TwitchAPIStreamProvider(EventProvider):
  @override
  async def run(self, bus: EventBus):
    context = bus.subscription.value
    twitch = await Twitch(
      app_id=context.config.providers.twitch.client_id,
      app_secret=context.config.providers.twitch.client_secret,
    )

    auth_scope = list(
      map(lambda x: AuthScope(x), context.config.providers.twitch.auth_scope)
    )
    helper = UserAuthenticationStorageHelper(
      twitch,
      auth_scope,
    )
    await helper.bind()

    chat = await _TwitchChat(
      twitch, bus
    )

    try:
      logger.info(f"Connected to {context.config.providers.twitch.sub}")
      await asyncio.Event().wait()
    finally:
      await chat.stop()
      await twitch.close()
      chat.incoming_sub.dispose()


class _TwitchChat:
  def __init__(
    self,
    twitch: Twitch,
    bus: EventBus
  ):
    self.twitch = twitch
    self.bus = bus
    self.incoming = bus.subscription
    self._loop: asyncio.AbstractEventLoop | None = None
    self.context = bus.subscription.value
    self.chat_messages: dict[str, ChatMessage] = {}
    self.room = self.context.config.providers.twitch.sub
    self.bot_id = self.context.config.providers.twitch.bot_id
    self.bot_user_id = self.context.config.providers.twitch.owner_id
    self.sub_user_id = self.context.config.providers.twitch.sub_id
    self.incoming_sub = self.incoming.subscribe(
      lambda ev: asyncio.create_task(self._on_incoming(ev))
    )

  def publish(self, event) -> None:
    if self._loop is not None:
      if self._loop.is_closed():
        return
      try:
        running_loop = asyncio.get_running_loop()
      except RuntimeError:
        running_loop = None
      if running_loop is not self._loop:
        self._loop.call_soon_threadsafe(self.bus.publish, event)
        return
    self.bus.publish(event)

  def __await__(self):
    async def closure():
      self._loop = asyncio.get_running_loop()
      self.chat = await Chat(self.twitch)
      self.chat.register_event(ChatEvent.READY, self.on_ready)
      self.chat.register_event(ChatEvent.MESSAGE, self.on_message)
      self.chat.room = self.room
      self.chat.start()

      self.eventsub = EventSubWebsocket(self.twitch)
      self.eventsub.start()
      tasks = [
        self.eventsub.listen_stream_offline(
          self.sub_user_id, self.on_offline
        ),
        self.eventsub.listen_stream_online(
          self.sub_user_id, self.on_online
        ),
        self.eventsub.listen_channel_update_v2(
          self.sub_user_id, self.on_channel_update
        ),
        self.eventsub.listen_channel_chat_message_delete(
          self.sub_user_id, self.bot_user_id, self.on_message_delete
        ),
        self.eventsub.listen_channel_chat_notification(
          self.sub_user_id, self.bot_user_id, self.on_notification
        ),
        self.eventsub.listen_channel_shared_chat_begin(
          self.sub_user_id, self.on_shared_chat_begin
        ),
        self.eventsub.listen_channel_shared_chat_update(
          self.sub_user_id, self.on_shared_chat_update
        ),
        self.eventsub.listen_channel_shared_chat_end(
          self.sub_user_id, self.on_shared_chat_end
        ),
        self.update_emotes(),
        self.update_info(),
        self.update_7tv_emotes()
      ]
      for task in tasks:
        asyncio.create_task(task)
      return self

    return closure().__await__()

  async def stop(self):
    self.chat.stop()
    self.emote_task.cancel()
    await self.eventsub.stop()

  async def update_info(self):
    has_stream = False
    async for stream in self.twitch.get_streams(user_id=[self.sub_user_id]):
      if stream.user_id == self.sub_user_id:
        has_stream = True
        self.publish(
          TwitchEvent.StreamInfo(
            title=stream.title,
            viewer_count=stream.viewer_count,
            category=stream.game_name,
          )
        )
        break

    if has_stream:
      self.publish(TwitchEvent.Online(is_online=True))
    else:
      pass
      # self.publish(TwitchEvent.Online(is_online=False))

  async def update_7tv_emotes(self):
    emotes_str = []
    async with aiohttp.ClientSession(trust_env=True) as session:
      async with session.get(
        f"https://7tv.io/v3/users/twitch/{self.sub_user_id}"
      ) as resp:
        if resp.status != 200:
          logger.warning(
            f"Failed to fetch 7tv emotes for user {self.sub_user_id}: {resp.status}, {resp.reason}"
          )
          return
        data = await resp.json()
        emotes = data["emote_set"]["emotes"]
        emotes_str = [emote["name"] for emote in emotes]
    self.publish(TwitchEvent.SvnTvEmoteUpdate(emotes=emotes_str))

  async def update_emotes(self):
    emotes_str = []
    cursor = None
    is_first = True
    allowed_emotes = self.context.config.providers.twitch.allowed_emotes
    allowed_emotes_compiled = list(
      map(lambda emote: re.compile(emote), allowed_emotes)
    )
    while cursor is not None or is_first:
      emotes = await self.twitch.get_user_emotes(self.bot_user_id, after=cursor)
      cursor = emotes.current_cursor()
      filtered_emotes = list(map(lambda d: d.name, emotes.data))
      filtered_emotes = list(
        filter(
          lambda emote: any(
            allowed.match(emote) for allowed in allowed_emotes_compiled
          ),
          filtered_emotes,
        )
      )
      emotes_str += filtered_emotes
      is_first = False
    self.publish(TwitchEvent.TwitchEmoteUpdate(emotes=emotes_str))

  async def _on_incoming(self, context: StreamContext):
    if isinstance(context.event, TwitchEvent.SendMessage):
      await self.send_response(context.event)

  async def send_response(self, event: TwitchEvent.SendMessage):
    if event.replies_to_id is not None:
      original_message = self.chat_messages.get(event.replies_to_id)
      if original_message is None:
        logger.warning(f"Message with id {event.replies_to_id} does not exist")
        return
      message = event.message.replace("!!!", "").lstrip()
      if self.bus.context.config.providers.twitch.enable_username_response_healing:
        message = heal_reply_username(
          message,
          original_message.user.name,
          getattr(original_message.user, "display_name", None),
        )
      await original_message.reply(message)
    else:
      await self.chat.send_message(self.room, event.message)

  async def on_offline(self, payload: StreamOfflineEvent):
    self.publish(TwitchEvent.Online(is_online=False))

  async def on_online(self, payload: StreamOnlineEvent):
    self.publish(TwitchEvent.Online(is_online=True))

  async def on_channel_update(self, payload: ChannelUpdateEvent):
    self.publish(TwitchEvent.StreamInfo(
      title=payload.event.title,
      category=payload.event.category_name
    ))

  async def on_message_delete(self, payload: ChannelChatMessageDeleteEvent):
    self.publish(TwitchEvent.MessageDeleted(
      message_id=payload.event.message_id,
      author=payload.event.target_user_login
    ))

  def _tier_to_number(self, tier: str) -> str:
    return tier.replace("000", "")

  async def on_notification(self, payload: ChannelChatNotificationEvent):
    data = payload.event
    self.publish(TwitchEvent.Notification(
      message_id=data.message_id,
      message=data.message.text,
      system_message=data.system_message,
      author=data.chatter_user_login if not data.chatter_is_anonymous else "Anonymous",
      subscription=TwitchEvent.Notification.Subscription(
        tier=self._tier_to_number(data.sub.sub_tier),
        duration_months=data.sub.duration_months,
        is_prime=data.sub.is_prime
      ) if data.sub else None,
      resubscription=TwitchEvent.Notification.Resubscription(
        tier=self._tier_to_number(data.resub.sub_tier),
        cumulative_months=data.resub.cumulative_months,
        duration_months=data.resub.duration_months,
        is_gift=data.resub.is_gift,
        gifter_is_anonmyous=data.resub.gifter_is_anonymous or False,
        gifter_name=data.resub.gifter_user_login,
        is_prime=data.resub.is_prime,
        streak_months=data.resub.streak_months
      ) if data.resub else None,
      subscription_gift=TwitchEvent.Notification.SubscriptionGift(
        tier=self._tier_to_number(data.sub_gift.sub_tier),
        duration_months=data.sub_gift.duration_months,
        cumulative_total=data.sub_gift.cumulative_total,
        recipient_name=data.sub_gift.recipient_user_login,
      ) if data.sub_gift else None,
      community_subscription_gift=TwitchEvent.Notification.CommunitySubscriptionGift(
        tier=self._tier_to_number(data.community_sub_gift.sub_tier),
        total=data.community_sub_gift.total,
        cumulative_total=data.community_sub_gift.cumulative_total,
      ) if data.community_sub_gift else None,
      gift_paid_upgrade=TwitchEvent.Notification.GiftPaidUpgrade(
        gifter_anonymous=data.gift_paid_upgrade.gifter_is_anonymous,
        gifter_name=data.gift_paid_upgrade.gifter_user_login,
      ) if data.gift_paid_upgrade else None,
      prime_paid_upgrade=TwitchEvent.Notification.PrimePaidUpgrade(
        tier=self._tier_to_number(data.prime_paid_upgrade.sub_tier),
      ) if data.prime_paid_upgrade else None,
      raid_plan=TwitchEvent.Notification.Raid(
        user_name=data.raid.user_login,
        viewer_count=data.raid.viewer_count,
      ) if data.raid else None,
      unraid=TwitchEvent.Notification.Unraid() if data.unraid else None,
      pay_it_forward=TwitchEvent.Notification.PayItForward(
        gifter_is_anonymous=data.pay_it_forward.gifter_is_anonymous,
        gifter_name=data.pay_it_forward.gifter_user_login,
      ) if data.pay_it_forward else None,
      announcement=TwitchEvent.Notification.Announcement(
        color=data.announcement.color,
      ) if data.announcement else None,
    ))

  async def on_shared_chat_begin(self, payload: ChannelSharedChatBeginEvent):
    self.publish(TwitchEvent.SharedChatUpdate(
      broadcaster_name=payload.event.broadcaster_user_login,
      host_name=payload.event.host_broadcaster_user_login,
      participants=list(map(lambda participant: participant.broadcaster_user_login, payload.event.participants)),
    ))

  async def on_shared_chat_update(self, payload: ChannelSharedChatUpdateEvent):
    self.publish(TwitchEvent.SharedChatUpdate(
      broadcaster_name=payload.event.broadcaster_user_login,
      host_name=payload.event.host_broadcaster_user_login,
      participants=list(map(lambda participant: participant.broadcaster_user_login, payload.event.participants)),
    ))

  async def on_shared_chat_end(self, payload: ChannelSharedChatEndEvent):
    self.publish(TwitchEvent.SharedChatUpdate(
      broadcaster_name=payload.event.broadcaster_user_login,
      host_name=payload.event.host_broadcaster_user_login,
      participants=[],
    ))

  async def on_ready(self, payload: EventData):
    await payload.chat.join_room(self.room)

  async def on_message(self, message: ChatMessage):
    self.chat_messages[message.id] = message
    payload = TwitchEvent.Message(
      id=message.id,
      message=message.text,
      author=message.user.name,
      replies_to_id=message.reply_parent_msg_id,
      is_fm=message.first
    )
    if payload.replies_to_id is not None:
      payload.replies_to = TwitchEvent.Message(
        id=message.reply_parent_msg_id,
        message=message.reply_parent_msg_body.replace("\\s", " "),
        author=message.reply_parent_user_login,
      )
    self.publish(payload)
