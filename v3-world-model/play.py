"""Play the real game and a world model side by side with the same keys.

Left: the real game. Right: the world model, which has seen only the first frame
and has been imagining every frame since from your key presses.

  W / S move   Left / Right turn   1 / 2 / 3 pick the model   R resync   N new map   Esc quit
  L look around: the model watches the real game make one full turn, so it has seen the whole room

python play.py --script out.png runs a fixed key sequence without a window and saves the screen.
"""

import argparse
import os

import numpy as np
import torch

from env import BACK, FORWARD, HEADINGS, LEFT, RIGHT, Maze
from model import Dreamer, load

MODELS = {"1": ("short", "A: 4-frame context"), "2": ("long", "B: 16-frame context"), "3": ("memory", "C: 4 frames + memory")}
SCALE, PAD = 6, 16
PANEL = 64 * SCALE


def main():
	ap = argparse.ArgumentParser()
	ap.add_argument("--seed", type=int, default=300_000)
	ap.add_argument("--model", default="3", choices=MODELS)
	ap.add_argument("--script", metavar="PNG", help="play a fixed key sequence without a window and save the screen here")
	args = ap.parse_args()
	if args.script:
		os.environ["SDL_VIDEODRIVER"] = "dummy"
	import pygame

	device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
	dreamers = {k: Dreamer(load(f"checkpoints/{name}.pt", device)[0], device) for k, (name, _) in MODELS.items()}
	pygame.init()
	screen = pygame.display.set_mode((2 * PANEL + 3 * PAD, PANEL + 90))
	pygame.display.set_caption("Real game vs world model")
	font = pygame.font.SysFont("menlo", 14)
	state = dict(seed=args.seed, key=args.model, steps=0)

	def resync(new_map=False):
		if new_map:
			state["seed"] += 1
			state["env"] = Maze(state["seed"])
		state["real"] = state["fake"] = state["env"].render()
		dreamers[state["key"]].reset(state["real"])
		state["steps"] = 0

	def act(a):
		state["real"] = state["env"].step(a)
		state["fake"] = dreamers[state["key"]].step(a)
		state["steps"] += 1

	def look_around():
		for _ in range(HEADINGS):
			state["real"] = state["fake"] = state["env"].step(LEFT)
			dreamers[state["key"]].observe(LEFT, state["real"])
			draw()
		state["steps"] = 0

	def draw():
		screen.fill((18, 18, 18))
		for i, (frame, title) in enumerate(((state["real"], "Real game (the rules)"),
				(state["fake"], f"World model {MODELS[state['key']][1]}"))):
			x = PAD + i * (PANEL + PAD)
			screen.blit(font.render(title, True, (235, 235, 235)), (x, 12))
			surf = pygame.surfarray.make_surface(np.ascontiguousarray(frame.swapaxes(0, 1)))
			screen.blit(pygame.transform.scale(surf, (PANEL, PANEL)), (x, 38))
		help_text = f"W/S move  arrows turn  1/2/3 model  R resync  L look around  N new map  steps: {state['steps']}"
		screen.blit(font.render(help_text, True, (160, 160, 160)), (PAD, PANEL + 54))
		pygame.display.flip()

	state["env"] = Maze(state["seed"])
	resync()

	if args.script:
		for a in [LEFT] * 24 + [FORWARD] * 6 + [BACK] * 6:
			act(a)
		draw()
		pygame.image.save(screen, args.script)
		print(f"saved {args.script} after {state['steps']} steps")
		return

	clock = pygame.time.Clock()
	keymap = [(pygame.K_w, FORWARD), (pygame.K_UP, FORWARD), (pygame.K_s, BACK), (pygame.K_DOWN, BACK),
		(pygame.K_LEFT, LEFT), (pygame.K_a, LEFT), (pygame.K_RIGHT, RIGHT), (pygame.K_d, RIGHT)]
	while True:
		for event in pygame.event.get():
			if event.type == pygame.QUIT or (event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE):
				return
			if event.type == pygame.KEYDOWN:
				if event.unicode in MODELS:
					state["key"] = event.unicode
					resync()
				elif event.key == pygame.K_r:
					resync()
				elif event.key == pygame.K_n:
					resync(new_map=True)
				elif event.key == pygame.K_l:
					look_around()
		pressed = pygame.key.get_pressed()
		for key, a in keymap:
			if pressed[key]:
				act(a)
				break
		draw()
		clock.tick(10)


if __name__ == "__main__":
	main()
