"""Verify the digital-clone boundary at the model and persistence layers."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from social_clone import CloneAccessError, CloneConversation
from social_graph import SocialGraph
from store import Store


class CapturingModel:
    def __init__(self, callback=None):
        self.calls = []
        self.callback = callback

    def complete(self, system, payload, *, as_json=False):
        self.calls.append((system, payload))
        if as_json:
            chosen = []
            for slot in payload['available_slots']:
                if slot['slot'] != 'episodic.vector_candidates' and slot['entries']:
                    selected = {'id': slot['id']}
                    if slot['type'] == 'structured':
                        selected['c'] = list(range(min(8, len(slot['entries']))))
                    chosen.append(selected)
            return json.dumps({'thinking': '', 'selected_slots': chosen})
        if self.callback:
            self.callback()
        texts = [state['text'] for state in payload['selected_memories']]
        return 'AI分身：' + ('，'.join(texts) or '暂无相关授权信息。')


class CapturingConsolidator:
    def __init__(self, callback=None):
        self.calls = []
        self.callback = callback

    def complete(self, system, payload, *, as_json=False):
        self.calls.append((system, payload))
        if self.callback:
            self.callback()
        episode = payload["new_turns"][-1]
        updates = [
            {"slot": "role.life_pattern", "key": "分身描述", "text": episode["reply"],
             "source_ids": [episode["id"]], "attribution": "observed",
             "temporal_scope": "", "status": "active"},
            {"slot": "relationship.state", "key": "交流主题", "text": episode["user_text"],
             "source_ids": [episode["id"]], "attribution": "observed",
             "temporal_scope": "", "status": "active"},
        ]
        return json.dumps({"updates": updates}, ensure_ascii=False)


class TestSocialClone(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'social.sqlite3'
        with SocialGraph(self.path) as graph:
            self.owner = graph.create_account('owner', '阿宁', 'owner-strong-password')
            self.visitor = graph.create_account('visitor', '林雨', 'visitor-strong-password')
            self.third = graph.create_account('third', '夏屿', 'third-strong-password')
            graph.request_friend(self.visitor.id, self.owner.username)
            graph.respond_friend(self.owner.id, self.visitor.id, True)
        with Store(self.path):
            pass

    def memory(self, owner, slot, key, text, *, scope='personal-assistant', attribution='explicit'):
        with Store(self.path) as store:
            episode = store.append_turn(owner.id, scope, text, '收到。')
            self.assertTrue(store.commit_states(owner.id, scope, store.pending_states(owner.id, scope), [{
                'slot': slot, 'key': key, 'text': text, 'source_ids': [episode.id],
                'status': 'active', 'attribution': attribution, 'temporal_scope': '',
            }]))

    def grant(self, slot='user.preference.life'):
        with SocialGraph(self.path) as graph:
            graph.set_sharing(self.owner.id, slot, 'selected', [self.visitor.id])
            graph.set_clone_access(self.owner.id, True)

    def test_only_authorized_self_memory_enters_mind_and_generation(self):
        self.memory(self.owner, 'user.preference.life', '茶', '授权：喜欢绿茶。')
        self.memory(self.owner, 'user.goal', '目标', '私密：计划搬家。')
        self.memory(self.owner, 'relationship.state', '伙伴', '关系秘密：夏屿住址。')
        self.memory(self.owner, 'user.preference.life', '推测', '推测：喜欢红茶。', attribution='inferred')
        self.memory(self.third, 'user.preference.life', '茶', '第三人秘密：奶茶。')
        self.memory(self.owner, 'user.preference.life', '访客', '其他会话秘密。', scope='clone:someone')
        self.grant()
        model = CapturingModel()
        clone = CloneConversation(self.path, model=model)
        state = clone.state(self.visitor.id, self.owner.id)
        self.assertEqual([entry['text'] for entry in state['profile']], ['授权：喜欢绿茶。'])
        self.assertEqual(state['turns'], [])
        result = clone.chat(self.visitor.id, self.owner.id, '阿宁喜欢什么？')
        self.assertEqual(result['text'], 'AI分身：授权：喜欢绿茶。')
        calls = json.dumps(model.calls, ensure_ascii=False)
        self.assertIn('授权：喜欢绿茶。', calls)
        for forbidden in ('私密：计划搬家。', '关系秘密：夏屿住址。', '推测：喜欢红茶。', '第三人秘密：奶茶。', '其他会话秘密。'):
            self.assertNotIn(forbidden, calls)
        with Store(self.path) as store:
            self.assertEqual(len(store.recent(self.visitor.id, f'clone:{self.owner.id}')), 1)
            self.assertEqual(len(store.recent(self.owner.id, 'personal-assistant')), 4)
            self.assertEqual(store.recent(self.third.id, f'clone:{self.owner.id}'), [])
        self.assertEqual(clone.state(self.visitor.id, self.owner.id)['turns'][0]['id'], result['episode_id'])
        self.assertEqual([item['id'] for item in clone.conversations(self.visitor.id)], [self.owner.id])
        self.assertEqual(clone.conversations(self.third.id), [])

    def test_conversation_requires_both_friendship_and_owner_opt_in(self):
        clone = CloneConversation(self.path, model=CapturingModel())
        for visitor in (self.visitor, self.third):
            with self.assertRaises(CloneAccessError) as error:
                clone.state(visitor.id, self.owner.id)
            self.assertEqual(error.exception.status, 403)
        self.grant()
        with self.assertRaises(CloneAccessError):
            clone.state(self.third.id, self.owner.id)
        with self.assertRaises(CloneAccessError):
            clone.state(self.owner.id, self.owner.id)
        with SocialGraph(self.path) as graph:
            graph.remove_friend(self.visitor.id, self.owner.id)
        with self.assertRaises(CloneAccessError):
            clone.chat(self.visitor.id, self.owner.id, '你好')

    def test_revoked_profile_stops_previous_clone_history_entering_prompt(self):
        self.memory(self.owner, 'user.preference.life', '茶', '秘密已经分享：喜欢绿茶。')
        self.grant()
        model = CapturingModel()
        clone = CloneConversation(self.path, model=model)
        clone.chat(self.visitor.id, self.owner.id, '喜欢什么？')
        model.calls.clear()
        with SocialGraph(self.path) as graph:
            graph.set_sharing(self.owner.id, 'user.preference.life', 'private', [])
        # Visitor still owns their earlier conversation. Current model context has no revoked profile.
        self.assertEqual(len(clone.state(self.visitor.id, self.owner.id)['turns']), 1)
        response = clone.chat(self.visitor.id, self.owner.id, '再聊聊近况吧。')
        self.assertNotIn('秘密已经分享', json.dumps(model.calls, ensure_ascii=False))
        self.assertEqual(response['text'], 'AI分身：暂无相关授权信息。')
        with SocialGraph(self.path) as graph:
            graph.set_clone_access(self.owner.id, False)
        self.assertEqual(clone.conversations(self.visitor.id), [])
        with self.assertRaises(CloneAccessError):
            clone.chat(self.visitor.id, self.owner.id, '最近怎样？')

    def test_concurrent_revocation_discards_generated_turn(self):
        self.memory(self.owner, 'user.preference.life', '茶', '授权：喜欢绿茶。')
        self.grant()
        def revoke():
            with SocialGraph(self.path) as graph:
                graph.set_sharing(self.owner.id, 'user.preference.life', 'private', [])
        clone = CloneConversation(self.path, model=CapturingModel(revoke))
        with self.assertRaises(CloneAccessError) as error:
            clone.chat(self.visitor.id, self.owner.id, '喜欢喝什么？')
        self.assertEqual(error.exception.status, 409)
        with Store(self.path) as store:
            self.assertEqual(store.recent(self.visitor.id, f'clone:{self.owner.id}'), [])
        with SocialGraph(self.path) as graph:
            self.assertEqual(graph.visited(self.visitor.id), [])

    def test_recall_only_indexes_current_snapshot(self):
        class Embedding:
            index_key = 'test-embedding'
            def __init__(self):
                self.inputs = []
            def embed(self, texts):
                self.inputs.extend(texts)
                return [[1.0, 0.0] for _ in texts]
        self.memory(self.owner, 'user.preference.life', '茶', '授权：喜欢绿茶。')
        self.grant()
        embedding = Embedding()
        clone = CloneConversation(self.path, model=CapturingModel(), embedding=embedding)
        clone.chat(self.visitor.id, self.owner.id, '你好。')
        self.assertTrue(clone.process_pending(self.visitor.id, self.owner.id))
        self.assertFalse(clone.process_pending(self.visitor.id, self.owner.id))
        self.assertTrue(any('授权：喜欢绿茶。' in text for text in embedding.inputs))
        with SocialGraph(self.path) as graph:
            graph.set_sharing(self.owner.id, 'user.preference.life', 'private', [])
        embedding.inputs.clear()
        clone.chat(self.visitor.id, self.owner.id, '再聊聊。')
        self.assertTrue(clone.process_pending(self.visitor.id, self.owner.id))
        self.assertNotIn('授权：喜欢绿茶。', '\n'.join(embedding.inputs))

    def test_interaction_memory_is_visitor_private_and_current_snapshot_only(self):
        self.memory(self.owner, 'user.preference.life', '茶', '授权：喜欢绿茶。')
        self.memory(self.owner, 'relationship.state', '秘密', '主人的私密关系。')
        self.grant()
        consolidator = CapturingConsolidator()
        model = CapturingModel()
        clone = CloneConversation(self.path, model=model, consolidator=consolidator)
        episode_id = clone.chat(self.visitor.id, self.owner.id, '访客专有的聊天主题。')['episode_id']
        self.assertTrue(clone.process_pending(self.visitor.id, self.owner.id))
        self.assertFalse(clone.process_pending(self.visitor.id, self.owner.id))
        notes = clone.state(self.visitor.id, self.owner.id)['interaction_memories']
        self.assertEqual({note['slot'] for note in notes}, {'role.life_pattern', 'relationship.state'})
        self.assertTrue(all(note['source_ids'] == (episode_id,) for note in notes))
        self.assertNotIn('主人的私密关系', json.dumps(consolidator.calls, ensure_ascii=False))
        # The same owner supplies no interaction notes to another authorized visitor.
        with SocialGraph(self.path) as graph:
            graph.request_friend(self.third.id, self.owner.username)
            graph.respond_friend(self.owner.id, self.third.id, True)
            graph.set_sharing(self.owner.id, 'user.preference.life', 'public', [])
            graph.set_clone_access(self.visitor.id, True)
        self.assertEqual(clone.state(self.third.id, self.owner.id)['interaction_memories'], [])
        self.assertEqual(clone.state(self.owner.id, self.visitor.id)['interaction_memories'], [])
        self.assertEqual(len(clone.state(self.visitor.id, self.owner.id)['interaction_memories']), 2)
        # A new profile gets an independent cursor and never reuses the revoked notes.
        with SocialGraph(self.path) as graph:
            graph.set_sharing(self.owner.id, 'user.preference.life', 'private', [])
        self.assertEqual(clone.state(self.visitor.id, self.owner.id)['interaction_memories'], [])
        model.calls.clear()
        clone.chat(self.visitor.id, self.owner.id, '新的访客主题。')
        self.assertNotIn('授权：喜欢绿茶。', json.dumps(model.calls, ensure_ascii=False))
        self.assertTrue(clone.process_pending(self.visitor.id, self.owner.id))
        notes = clone.state(self.visitor.id, self.owner.id)['interaction_memories']
        self.assertEqual(len(notes), 2)
        self.assertNotIn('授权：喜欢绿茶。', json.dumps(notes, ensure_ascii=False))
        self.assertFalse(clone.process_pending(self.visitor.id, self.owner.id))
        # Reopening the conversation preserves the snapshot's states and checkpoint.
        reopened = CloneConversation(self.path, model=model, consolidator=consolidator)
        self.assertEqual(reopened.state(self.visitor.id, self.owner.id)['interaction_memories'], notes)
        self.assertFalse(reopened.process_pending(self.visitor.id, self.owner.id))

    def test_revocation_during_interaction_consolidation_prevents_commit(self):
        self.memory(self.owner, 'user.preference.life', '茶', '授权：喜欢绿茶。')
        self.grant()
        def revoke():
            with SocialGraph(self.path) as graph:
                graph.set_sharing(self.owner.id, 'user.preference.life', 'private', [])
        clone = CloneConversation(
            self.path, model=CapturingModel(), consolidator=CapturingConsolidator(revoke)
        )
        clone.chat(self.visitor.id, self.owner.id, '原互动。')
        with self.assertRaises(CloneAccessError) as error:
            clone.process_pending(self.visitor.id, self.owner.id)
        self.assertEqual(error.exception.status, 409)
        with Store(self.path) as store:
            self.assertEqual(store._db.execute(
                "SELECT COUNT(*) FROM state_entries WHERE user_id=? AND character_id LIKE 'clone:%:interaction:%'",
                (self.visitor.id,),
            ).fetchone()[0], 0)
        self.assertEqual(clone.state(self.visitor.id, self.owner.id)['interaction_memories'], [])


if __name__ == '__main__':
    unittest.main()
