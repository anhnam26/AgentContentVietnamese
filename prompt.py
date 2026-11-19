"""Run an interactive terminal with the original 110M model."""
import argparse
import re

from newsroom.student import generate_completion, load_student


WORDS = re.compile(r'[^\W_]+')
QUESTION_WORDS = frozenset(
    'cho t\u00f4i m\u00ecnh b\u1ea1n l\u00e0 c\u1ee7a g\u00ec n\u00e0o ai \u0111\u00e2u bao nhi\u00eau t\u1ea1i sao v\u00ec c\u00f3 kh\u00f4ng nh\u01b0 th\u1ebf n\u00ean \u0111\u1ec3'.split()
)
GREETINGS = {'hello', 'hi', 'alo', 'ch\u00e0o', 'xin ch\u00e0o', 'ch\u00e0o b\u1ea1n'}
GREETING_EXAMPLE = 'H\u1ecfi: Ch\u00e0o bu\u1ed5i s\u00e1ng!\n\u0110\u00e1p: Xin ch\u00e0o b\u1ea1n, ch\u00fac b\u1ea1n m\u1ed9t ng\u00e0y t\u1ed1t l\u00e0nh!\n\n'


def answer_question(model, tokenizer, question, previous):
    question_words = WORDS.findall(question.casefold())
    greeting = ' '.join(question_words) in GREETINGS
    topics = set(question_words) - QUESTION_WORDS
    if greeting:
        prompt = f'{GREETING_EXAMPLE}H\u1ecfi: {question}\n\u0110\u00e1p:'
    else:
        prompt = f'C\u00e2u h\u1ecfi: {question}\nTr\u1ea3 l\u1eddi:'

    previous_words = WORDS.findall(previous.casefold())
    repeated = ''
    for _ in range(4):
        answer = generate_completion(model, tokenizer, prompt, max_new_tokens=96,
                                     stop_on_repetition=True, stop_at_sentence=True, temperature=0.55)
        words = WORDS.findall(answer.casefold())
        if not words or words == question_words:
            continue
        phrases = list(zip(words, words[1:], words[2:]))
        if len(phrases) != len(set(phrases)):
            continue
        if greeting:
            if 'ch\u00e0o' not in words:
                continue
        elif answer.rstrip('"\u201d').endswith('?') or len(topics.intersection(words)) < min(2, len(topics)):
            continue
        if words != previous_words:
            return answer
        repeated = answer
    return repeated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--device', choices=('auto', 'cpu', 'cuda'), default='auto')
    args = parser.parse_args()

    import torch

    device = args.device
    if device == 'auto':
        device = 'cuda' if torch.cuda.is_available() else 'cpu'
    if device == 'cpu':
        torch.set_num_threads(4)

    print(f'Model 110M ({device}). Nh\u1eadp /exit \u0111\u1ec3 tho\u00e1t.', flush=True)
    model, tokenizer = load_student(device)
    previous_answers = {}
    while True:
        try:
            text = input('\nPrompt> ').strip()
            if text == '/exit':
                return
            if text:
                key = ' '.join(text.casefold().split())
                answer = answer_question(model, tokenizer, text, previous_answers.get(key, ''))
                if answer:
                    previous_answers[key] = answer
                print(answer or '[Model ch\u01b0a sinh \u0111\u01b0\u1ee3c c\u00e2u tr\u1ea3 l\u1eddi ph\u00f9 h\u1ee3p]', flush=True)
        except (EOFError, KeyboardInterrupt):
            return


if __name__ == '__main__':
    main()
