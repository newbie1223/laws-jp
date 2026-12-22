"""合成データによる単体テスト（ネットワーク不要）。

実行: python3 -m unittest builder.test_builder
"""
import unittest

from .bootstrap import commit_date
from .crossref import TitleIndex, kanji_to_int, linkify, relative_link
from .history import RevisionEvent, commit_timestamp, group_events
from .indexgen import generate_indexes, kana_row
from .layout import build_law_files
from .render import render_law
from .verify import verify


def node(tag, children, attr=None):
    return {"tag": tag, "attr": attr or {}, "children": children}


def sentence(text):
    return node("Sentence", [text])


def paragraph(text, num="1", num_text=""):
    return node("Paragraph", [
        node("ParagraphNum", [num_text] if num_text else []),
        node("ParagraphSentence", [sentence(text)]),
    ], {"Num": num})


def article(num, title, caption, paras):
    children = []
    if caption:
        children.append(node("ArticleCaption", [caption]))
    children.append(node("ArticleTitle", [title]))
    children += paras
    return node("Article", children, {"Num": num})


SAMPLE = {
    "law_info": {"law_id": "999AC0000000001", "law_num": "令和元年法律第一号",
                 "law_type": "Act", "promulgation_date": "2019-05-01"},
    "revision_info": {
        "law_revision_id": "999AC0000000001_20190501_000000000000000",
        "law_type": "Act", "law_title": "試験法", "law_title_kana": "しけんほう",
        "abbrev": None, "category": "その他", "updated": "2019-05-01T00:00:00+09:00",
        "amendment_promulgate_date": "2019-05-01",
        "amendment_enforcement_date": "2019-05-01",
        "amendment_enforcement_comment": None,
        "amendment_law_id": "", "amendment_law_title": "",
        "amendment_law_num": None, "repeal_status": "None", "repeal_date": None,
    },
    "law_full_text": node("Law", [node("LawBody", [
        node("LawTitle", ["試験法"]),
        node("MainProvision", [
            node("Chapter", [
                node("ChapterTitle", ["第一章　総則"]),
                article("1", "第一条", "（目的）",
                        [paragraph("この法律は試験である。第二条の規定による。")]),
                article("1_2", "第一条の二", "", [paragraph("枝番の条。")]),
                article("2", "第二条", "",
                        [paragraph("民法第七百九条及び存在しない第九十九条を参照。")]),
            ], {"Num": "1"}),
        ]),
        node("SupplProvision", [
            node("SupplProvisionLabel", ["附　則"]),
            article("1", "第一条", "", [paragraph("附則の第一条。")]),
        ]),
        node("AppdxTable", [
            node("AppdxTableTitle", ["別表"]),
            node("TableStruct", [node("Table", [
                node("TableRow", [
                    node("TableColumn", [sentence("名称")]),
                    node("TableColumn", [sentence("値|パイプ")]),
                ]),
            ])]),
        ]),
    ])]),
}


class RenderTest(unittest.TestCase):
    def test_anchors_and_no_text_loss(self):
        files, rendered, split = build_law_files(SAMPLE)
        self.assertFalse(split)
        md = next(iter(files.values()))
        self.assertIn('<a name="art-1"></a>', md)
        self.assertIn('<a name="art-1-2"></a>', md)
        self.assertIn('<a name="suppl-1-art-1"></a>', md)
        self.assertIn("第一条（目的）", md)
        self.assertIn("値\\|パイプ", md)
        result = verify(SAMPLE, md)
        self.assertEqual(result["missing"], [])
        self.assertEqual(result["duplicate_anchors"], [])

    def test_crossref(self):
        index = TitleIndex()
        index.add("民法", "129AC0000000089")
        index.add("試験法", "999AC0000000001")
        files, _, _ = build_law_files(
            SAMPLE, title_index=index,
            path_of_law=lambda lid: f"laws/act/{lid[:3]}/{lid}.md")
        md = next(iter(files.values()))
        self.assertIn("[第二条](#art-2)", md)               # 自法内
        self.assertIn("[民法第七百九条](../129/129AC0000000089.md)", md)
        self.assertNotIn("[第九十九条]", md)                # 実在しない条は触らない


class CrossrefTest(unittest.TestCase):
    def test_kanji(self):
        self.assertEqual(kanji_to_int("七百九"), 709)
        self.assertEqual(kanji_to_int("千二十四"), 1024)
        self.assertEqual(kanji_to_int("十"), 10)
        self.assertIsNone(kanji_to_int("条"))

    def test_relative_link(self):
        self.assertEqual(relative_link("index/act/あ.md", "laws/act/129/x.md"),
                         "../../laws/act/129/x.md")
        self.assertEqual(relative_link("README.md", "index/recent.md"),
                         "index/recent.md")


class HistoryTest(unittest.TestCase):
    def _event(self, law_id, enforced, promulgated, amendment_id):
        return RevisionEvent(law_id, {"law_num": "x"}, {
            "law_revision_id": f"{law_id}_{enforced.replace('-', '')}_{amendment_id}",
            "law_title": law_id,
            "amendment_enforcement_date": enforced,
            "amendment_promulgate_date": promulgated,
            "amendment_law_id": amendment_id,
            "amendment_law_title": "改正法",
            "repeal_status": "None",
        })

    def test_grouping_and_order(self):
        events = [
            self._event("A", "2020-04-01", "2019-05-01", "AM2"),
            self._event("B", "2020-04-01", "2019-05-01", "AM2"),
            self._event("A", "2020-04-01", "2017-06-01", "AM1"),
            self._event("A", "2019-01-01", "2018-01-01", "AM0"),
        ]
        groups = group_events(events)
        self.assertEqual([g.amendment_id for g in groups], ["AM0", "AM1", "AM2"])
        self.assertEqual(len(groups[2].events), 2)

    def test_pre_1970_timestamp(self):
        self.assertEqual(commit_timestamp("1872-11-09"),
                         commit_timestamp("1970-01-02"))

    def test_pre_1970_commit_date(self):
        # 日次更新で 1965 年施行の法令が新規に現れても git commit が落ちない
        self.assertEqual(commit_date("1965-12-18"), "1970-01-02")
        self.assertEqual(commit_date("2026-12-22"), "2026-12-22")


class IndexTest(unittest.TestCase):
    def test_kana_row(self):
        self.assertEqual(kana_row("みんぽう"), "ま")
        self.assertEqual(kana_row("がっこう"), "か")
        self.assertEqual(kana_row(""), "その他")

    def test_generate(self):
        state = {
            "manifest": {"laws": {"129AC0000000089": {
                "law_type": "Act", "law_num": "明治二十九年法律第八十九号",
                "era": "Meiji", "promulgation_date": "1896-04-27",
                "title": "民法", "title_kana": "みんぽう", "abbrev": "",
                "enforced": "2026-06-24", "status": "CurrentEnforced",
                "repeal_status": "None", "repeal_date": "",
                "files": ["laws/act/129/129AC0000000089/README.md"],
                "split": True,
            }}},
            "upcoming": {"revisions": [
                {"law_id": "129AC0000000089", "title": "民法",
                 "scheduled_date": "2005-10-01", "amendment_title": "古い改正"},
                {"law_id": "129AC0000000089", "title": "民法",
                 "scheduled_date": "2027-04-01", "amendment_title": "未来の改正"},
                # 同じ法令・改正法令・施行日のリビジョンが複数ある状態
                {"law_id": "129AC0000000089", "title": "民法",
                 "scheduled_date": "2027-04-01", "amendment_title": "未来の改正"},
                {"law_id": "129AC0000000089", "title": "民法",
                 "scheduled_date": "2027-04-01", "amendment_title": "別の未来の改正"},
            ]},
            "recent": {"events": [
                # 日次更新の差し込みで古い施行日が前に来た状態と、
                # 訂正の再適用による同一イベントの重複
                {"date": "2026-12-01", "amendment_title": "少し前の改正",
                 "laws": [{"title": "民法",
                           "path": "laws/act/129/129AC0000000089/README.md"}]},
                {"date": "2026-12-11", "amendment_title": "新しい改正",
                 "laws": [{"title": "民法",
                           "path": "laws/act/129/129AC0000000089/README.md"}]},
                {"date": "2026-12-11", "amendment_title": "新しい改正",
                 "laws": [{"title": "民法",
                           "path": "laws/act/129/129AC0000000089/README.md"}]},
            ]},
        }
        files = generate_indexes(state, "2026-12-13")
        # 最近の改正は施行日の新しい順で、重複は1件だけ
        self.assertLess(files["README.md"].index("新しい改正"),
                        files["README.md"].index("少し前の改正"))
        self.assertEqual(files["index/recent.md"].count("新しい改正"), 1)
        self.assertIn("民法", files["index/act/ま.md"])
        # 施行日を過ぎた未施行リビジョンは一覧に出さない
        self.assertNotIn("古い改正", files["index/upcoming.md"])
        self.assertNotIn("古い改正", files["README.md"])
        self.assertIn("未来の改正", files["index/upcoming.md"])
        self.assertIn("未来の改正", files["README.md"])
        # 見分けのつかない未施行の重複行は1件に畳み、別の改正は残す
        self.assertEqual(files["index/upcoming.md"].count("| 未来の改正 |"), 1)
        self.assertEqual(files["README.md"].count("| 未来の改正 |"), 1)
        self.assertIn("別の未来の改正", files["index/upcoming.md"])
        self.assertIn("laws-jp", files["README.md"])
        for path, content in files.items():
            self.assertLess(len(content.encode()), 500 * 1024, path)


if __name__ == "__main__":
    unittest.main()
