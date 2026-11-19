"""Run an interactive terminal with the original 110M model."""
import argparse

from newsroom.student import generate_completion, load_student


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
    while True:
        try:
            text = input('\nPrompt> ').strip()
            if text == '/exit':
                return
            if text:
                prompt = f'C\u00e2u h\u1ecfi: {text}\nTr\u1ea3 l\u1eddi:'
                answer = generate_completion(model, tokenizer, prompt, max_new_tokens=96,
                                             stop_on_repetition=True, stop_at_sentence=True)
                print(answer or '[Model ch\u01b0a sinh \u0111\u01b0\u1ee3c c\u00e2u ho\u00e0n ch\u1ec9nh]', flush=True)
        except (EOFError, KeyboardInterrupt):
            return


if __name__ == '__main__':
    main()
