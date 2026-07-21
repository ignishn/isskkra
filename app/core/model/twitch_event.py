from typing import Optional, override

from pydantic import Field

from app.core.model import CommonEvents
from app.core.model.event import Modality, StreamEvent, metadata


class TwitchEvent:
  @metadata(platform="twitch")
  class Message(StreamEvent):
    id: str
    message: str
    author: str
    replies_to_id: str | None = None
    replies_to: Optional["TwitchEvent.Message"] = None
    is_fm: bool = Field(default=False)

    @override
    def as_message(self) -> "CommonEvents.Message | None":
      return CommonEvents.Message(
        id=self.id,
        message=self.message,
        author=self.author,
        replies_to_id=self.replies_to_id,
        platform=self.__metadata__.platform
      )

  @metadata(compactable=False, max_count=1, platform="twitch")
  class StreamInfo(StreamEvent):
    title: str
    category: str
    viewer_count: int | None = None

  @metadata(
    is_safe=True,
    ignorable=True,
    compactable=False,
    max_count=2,
    platform="twitch",
    is_system=True)
  class Online(StreamEvent):
    is_online: bool

  @metadata(is_safe=True, compactable=False, max_count=1, platform="twitch", is_system=True)
  class TwitchEmoteUpdate(StreamEvent):
    emotes: list[str]

  @metadata(is_safe=True, compactable=False, max_count=1, platform="twitch", is_system=True)
  class SvnTvEmoteUpdate(StreamEvent):
    emotes: list[str]

  @metadata()
  class Raid(StreamEvent):
    from_name: str
    viewer_count: int

  @metadata()
  class ChannelUpdate(StreamEvent):
    title: str
    game_name: str
    language: str
    is_mature: bool

  @metadata()
  class MessageDeleted(StreamEvent):
    message_id: str
    author: str

  @metadata()
  class Notification(StreamEvent):
    class Subscription(StreamEvent):
      tier: str
      duration_months: int
      is_prime: bool

    class Resubscription(StreamEvent):
      tier: str
      cumulative_months: int
      duration_months: int
      is_gift: bool
      gifter_is_anonmyous: bool
      gifter_name: str | None
      is_prime: bool
      streak_months: int

    class SubscriptionGift(StreamEvent):
      tier: str
      duration_months: int
      cumulative_total: int | None
      recipient_name: str

    class CommunitySubscriptionGift(StreamEvent):
      tier: str
      total: int
      cumulative_total: int | None

    class GiftPaidUpgrade(StreamEvent):
      gifter_anonymous: bool
      gifter_name: str | None

    class PrimePaidUpgrade(StreamEvent):
      tier: str

    class Raid(StreamEvent):
      user_name: str
      viewer_count: int

    class Unraid(StreamEvent):
      pass

    class PayItForward(StreamEvent):
      gifter_is_anonymous: bool
      gifter_name: str | None

    class Announcement(StreamEvent):
      color: str

    message_id: str
    message: str
    author: str
    system_message: str | None
    subscription: Subscription | None = None
    resubscription: Resubscription | None = None
    subscription_gift: SubscriptionGift | None = None
    community_subscription_gift: CommunitySubscriptionGift | None = None
    gift_paid_upgrade: GiftPaidUpgrade | None = None
    prime_paid_upgrade: PrimePaidUpgrade | None = None
    raid_plan: Raid | None = None
    unraid: Unraid | None = None
    pay_it_forward: PayItForward | None = None
    announcement: Announcement | None = None

  @metadata(platform="twitch", is_system=True)
  class SharedChatUpdate(StreamEvent):
    broadcaster_name: str
    host_name: str
    participants: list[str]

  @metadata(platform="twitch")
  class SendMessage(StreamEvent):
    message: str
    replies_to_id: str | None = None

  @metadata(
    is_safe=True,
    compactable=False,
    max_count=5,
    modality=Modality.Image(
      payload_field="b64encoded_frame"
    ),
    platform="twitch"
  )
  class StreamFrame(StreamEvent):
    b64encoded_frame: str = Field(repr=False)

  @metadata(
    compactable=True,
    max_count=5,
    modality=Modality.Text(fallback_for=Modality.Image),
    platform="twitch"
  )
  class StreamFrameDescription(StreamEvent):
      description: str

  @metadata(
    is_safe=True,
    max_count=5,
    modality=Modality.Video(payload_field="payload", video_format="webm"),
    platform="twitch"
  )
  class StreamVideoFragment(StreamEvent):
    payload: str = Field(repr=False)

  @metadata(
    max_count=10,
    modality=Modality.Text(fallback_for=Modality.Video),
    platform="twitch"
  )
  class StreamVideoDescription(StreamEvent):
      description: str

  @metadata(
    is_safe=True,
    max_count=5,
    modality=Modality.Audio(payload_field="payload", audio_format="mp3"),
    platform="twitch"
  )
  class StreamAudioFragment(StreamEvent):
    payload: str = Field(repr=False)
