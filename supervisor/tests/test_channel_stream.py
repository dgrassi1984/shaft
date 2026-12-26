"""Channel streaming through the existing fake Codex app-server, without network."""
import json
import unittest
from unittest import mock

from supervisor import planchannel
from supervisor.tests import test_codexcli as fixtures


def chunks(lines):
    return [json.loads(line[5:]) for line in lines
            if line.startswith(b'data:') and line.strip() != b'data: [DONE]']


class ChannelStreamTest(unittest.TestCase):
    setUp = fixtures.ChannelTest.setUp
    use = fixtures.ChannelTest.use
    extend = fixtures.ChannelTest.extend

    def test_text_arrives_before_turn_completed_and_replays(self):
        """Guard M0: Tundra's first words were held until its step ended."""
        self.use([[{'text': 'hello world', 'deltas': ['hello', ' world'], 'gap': .15}, {'usage': 12}]])
        stream = self.channel.stream(fixtures.body())
        first = next(stream)
        self.assertEqual(chunks([first])[0]['choices'][0]['delta'], {'content': 'hello'})
        self.assertFalse(self.channel._step.event.is_set())
        replay = self.channel.stream(fixtures.body())
        self.assertEqual(next(replay), first)
        rest = list(stream)
        self.assertEqual(list(replay), rest)
        self.assertEqual(chunks([first, *rest]), [
            {'choices': [{'index': 0, 'delta': {'content': 'hello'}, 'finish_reason': None}]},
            {'choices': [{'index': 0, 'delta': {'content': ' world'}, 'finish_reason': None}]},
            {'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]},
            {'choices': [], 'usage': {'prompt_tokens': 12, 'completion_tokens': 2, 'shaft_session': 'new'}, 'shaft_same_turn': False}])
        self.assertEqual(rest[-2:], [b'data: [DONE]\n', b'\n'])
        self.record.assert_called_once_with('usage-label', 'codex/gpt-6-astra', 12, 2, None,
            self.channel._step.started, 'stop', None, cache={'cached_input_tokens': 3}, source=None)

    def test_disagreement_after_forwarded_delta_keeps_streamed_text(self):
        """A final text mismatch failed the reply after text had already been streamed."""
        self.use([[{'id': 'a', 'delta': 'hello'}, {'wait': True},
                   {'id': 'a', 'text': 'different', 'deltas': []},
                   {'id': 'b', 'text': 'prefix friend!', 'deltas': ['friend']},
                   {'finish': 'completed', 'items': [{'type': 'agentMessage', 'id': 'a', 'text': 'different'},
                                                    {'type': 'agentMessage', 'id': 'b', 'text': 'prefix friend!'}]}]])
        request = fixtures.body()
        stream = self.channel.stream(request)
        first = next(stream)
        self.assertEqual(chunks([first])[0]['choices'][0]['delta'], {'content': 'hello'})
        self.binary.with_suffix('.release').touch()
        data = chunks([first, *stream])
        self.assertEqual([c['delta']['content'] for row in data for c in row['choices'] if 'content' in c['delta']],
                         ['hello', 'friend', '!'])
        self.assertEqual(fixtures.assistant(self.channel.complete(request))['content'], 'hellofriend!')
        self.assertEqual([line for line in self.logs if 'disagrees' in line], [
            'Codex text disagrees with deltas: streamed=5 final=9',
            'Codex text disagrees with deltas: streamed=6 final=14'])
        self.assertIsNone(self.record.call_args.args[7])

    def test_text_during_hold_is_streamed_by_the_next_step(self):
        """Codex lost a first delta or a whole message received while a tool call was held."""
        self.use([[{'call': 1}, {'usage': 10}, {'wait': True},
                   {'text': 'A whole message. ', 'id': 'whole', 'deltas': []},
                   {'delta': 'Do', 'id': 'split'}, {'usage': 20}],
                  [{'text': 'Done', 'id': 'split', 'deltas': ['ne']},
                   {'finish': 'completed', 'items': [
                       {'type': 'agentMessage', 'id': 'whole', 'text': 'A whole message. '},
                       {'type': 'agentMessage', 'id': 'split', 'text': 'Done'}]}]])
        request = fixtures.body()
        first = self.channel.complete(request)
        held = self.channel._step
        self.binary.with_suffix('.release').touch()
        with self.channel._cv:
            self.assertTrue(self.channel._cv.wait_for(lambda: held.usage['prompt_tokens'] == 30, timeout=fixtures.WAIT_S))
        self.assertEqual(held.deltas, [])
        self.assertEqual(fixtures.assistant(first)['content'], '')
        self.assertEqual(self.channel.complete(request)['choices'], first['choices'])
        delta = self.extend(request, first, [('call-1', 'result')])
        data = chunks(list(self.channel.stream(delta)))
        self.assertEqual([c['delta']['content'] for row in data for c in row['choices'] if 'content' in c['delta']],
                         ['A whole message. Do', 'ne'])
        self.assertEqual(fixtures.assistant(self.channel.complete(delta))['content'], 'A whole message. Done')

    def test_tool_text_suffix_calls_usage_and_complete_unchanged(self):
        """Guard against lost final suffixes, changed tool arguments, or counted held turns."""
        self.use([[{'text': 'checking now', 'deltas': ['checking']}, {'call': 1}]])
        request = fixtures.body()
        data = chunks(list(self.channel.stream(request)))
        call = {'id': 'call-1', 'type': 'function', 'function': {'name': 'echo', 'arguments': '{"n": 1}'}}
        self.assertEqual(data, [
            {'choices': [{'index': 0, 'delta': {'content': 'checking'}, 'finish_reason': None}]},
            {'choices': [{'index': 0, 'delta': {'content': ' now'}, 'finish_reason': None}]},
            {'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, **call}]}, 'finish_reason': None}]},
            {'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}]},
            {'choices': [], 'usage': {'prompt_tokens': 0, 'completion_tokens': 0, 'shaft_session': 'new'}, 'shaft_same_turn': True}])
        expected = {'id': f'codex-{id(self.channel._step)}', 'object': 'chat.completion', 'model': 'codex/gpt-6-astra',
                    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'checking now',
                    'tool_calls': [call]}, 'finish_reason': 'tool_calls'}],
                    'usage': {'prompt_tokens': 0, 'completion_tokens': 0, 'shaft_session': 'new'}, 'shaft_same_turn': True}
        self.assertEqual(json.dumps(self.channel.complete(request)), json.dumps(expected))
        self.record.assert_not_called()
        self.channel.close()
        self.record.assert_called_once_with('usage-label', 'codex/gpt-6-astra', 0, 0, None,
            self.channel._step.started, 'tool_calls', None, cache={'cached_input_tokens': 0}, source=None)

    def test_complete_plain_result_unchanged(self):
        """Guard the non-stream completion wire format while introducing streaming."""
        self.use([[{'text': 'hello', 'deltas': ['hel', 'lo']}, {'usage': 12}]])
        reply = self.channel.complete(fixtures.body())
        expected = {'id': f'codex-{id(self.channel._step)}', 'object': 'chat.completion', 'model': 'codex/gpt-6-astra',
                    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'hello'}, 'finish_reason': 'stop'}],
                    'usage': {'prompt_tokens': 12, 'completion_tokens': 2, 'shaft_session': 'new'}, 'shaft_same_turn': False}
        self.assertEqual(json.dumps(reply).encode(), json.dumps(expected).encode())

    def test_provider_without_deltas_emits_final_text(self):
        """Guard Grok's buffered text when the shared channel gains streaming."""
        channel = planchannel.Channel('broker', 'usage', lambda _: None)
        step = planchannel.Step('grok/example', 'anchor', text='hello', finish='stop')
        step.event.set()
        with mock.patch.object(channel, '_select', return_value=step):
            data = chunks(list(channel.stream({})))
        self.assertEqual(data, [
            {'choices': [{'index': 0, 'delta': {'content': 'hello'}, 'finish_reason': None}]},
            {'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]},
            {'choices': [], 'usage': {'prompt_tokens': 0, 'completion_tokens': 0, 'shaft_session': 'new'}, 'shaft_same_turn': False}])
