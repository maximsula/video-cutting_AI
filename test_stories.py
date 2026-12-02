import unittest

from media import Clip, Word
from stories import _candidate, _overlap, sentences, transcript_windows


class StoryBoundaryTests(unittest.TestCase):
    def test_end_phrase_excludes_the_next_question_inside_one_asr_line(self):
        words = [
            Word(0, 0.6, "Как"), Word(0.6, 1, "началось?"),
            Word(1.2, 1.8, "Начал."), Word(6, 6.4, "Мы"),
            Word(6.4, 6.9, "уехали"), Word(15, 15.4, "и"), Word(16, 16.4, "вернулись."),
            Word(22, 22.4, "Вот"), Word(22.4, 23, "так"), Word(23, 23.6, "всё"),
            Word(23.6, 24.0, "закончилось"), Word(24.10, 24.3, "А"),
            Word(24.3, 25, "дальше?"),
        ]
        rows = sentences(words)
        candidate = _candidate({
            "first": 1, "last": len(rows), "kind": "story", "title": "Поездка",
            "reason": "Рассказ о поездке.", "score": 8, "end_words": "всё закончилось",
        }, 0, len(rows), rows, 26)
        self.assertAlmostEqual(candidate.end, 24.05)

    def test_complete_three_minute_story_keeps_its_duration(self):
        rows = sentences([Word(second, second + 1, f"Реплика {second}.") for second in range(0, 190, 10)])
        candidate = _candidate({
            "first": 1, "last": len(rows), "kind": "story", "title": "О поездке",
            "reason": "Завязка и развязка.", "score": 9,
        }, 0, len(rows), rows, 190)
        self.assertGreater(candidate.end - candidate.start, 180)

    def test_windows_cover_a_story_across_the_first_window_edge(self):
        rows = sentences([Word(second, second + 1, "Реплика.") for second in range(0, 800, 10)])
        first_story_line, last_story_line = 32, 52
        self.assertTrue(any(first <= first_story_line < last_story_line < end
                            for first, end in transcript_windows(rows)))

    def test_overlapping_suggestions_are_removed_but_adjacent_stories_are_kept(self):
        story = Clip(0, 60, "История")
        self.assertTrue(_overlap(story, Clip(32, 92, "Повтор")))
        self.assertFalse(_overlap(story, Clip(59, 90, "Следующая история")))


if __name__ == "__main__":
    unittest.main()
