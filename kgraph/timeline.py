from .model import AttrFact, Event, FamilyFact, Person, Story


def is_visible(fact: FamilyFact | AttrFact, event_id: int) -> bool:
    return fact.valid_from <= event_id and (fact.valid_to is None or event_id < fact.valid_to)


def visible_people(story: Story, event_id: int) -> list[Person]:
    return [p for p in story.people.values() if p.exists_from <= event_id]


def visible_family(story: Story, event_id: int) -> list[FamilyFact]:
    return [fact for fact in story.family if is_visible(fact, event_id)]


def visible_attrs(story: Story, event_id: int) -> list[AttrFact]:
    return [fact for fact in story.attrs if is_visible(fact, event_id)]


def append_event(story: Story, label: str) -> int:
    event_id = story.events[-1].id + 1
    story.events.append(Event(event_id, label))
    story.cursor = event_id
    return event_id


def go_to(story: Story, event_id: int) -> None:
    if not any(event.id == event_id for event in story.events):
        raise ValueError(f"Unknown event id {event_id}")
    story.cursor = event_id


def is_at_latest(story: Story) -> bool:
    return story.cursor == story.events[-1].id
