"""JSON Schema used for constrained decoding (GBNF) of the model's step list.

llama.cpp converts a JSON schema into a GBNF grammar, so the answer is
guaranteed to be *syntactically* valid: no unterminated strings, no Markdown
fences, no prose wrapped around JSON. That is exactly the failure the log kept
showing, where a bedtime story came back as an unterminated string and the
answer was discarded.

The schema deliberately does *not* try to encode semantics. Which action
should be called, with what arguments, and whether a guess was spoken before a
search are all the validator's job, because a grammar can express "a string"
but not "you should have searched first".
"""

from robot.actions import ACTION_DESCRIPTIONS

SPEAK_KEY = "speak"
ACTION_KEY = "action"
ARGS_KEY = "args"


def build_step_schema() -> dict:
    """Build the JSON schema for the model's step list.

    Returns:
        A schema for an array of steps, each of which is a speak-only step, an
        action step, or the combined action+speak form the prompt allows.

    Only constructs supported by llama.cpp's json-schema-to-grammar are used:
    type, properties, required, additionalProperties, enum and anyOf. In
    particular no ``$ref`` (the builder raises "Unresolved $ref") and no
    ``minItems``: an empty array is legal at the grammar level and is rejected
    later by the validator, which is the right place for that rule.
    """
    names = sorted(ACTION_DESCRIPTIONS)
    action_name = {"type": "string", "enum": names}
    args = {"type": "object"}
    speak = {"type": "string"}

    def step(properties: dict, required: list[str]) -> dict:
        return {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        }

    return {
        "type": "array",
        "items": {
            "anyOf": [
                step({SPEAK_KEY: speak}, [SPEAK_KEY]),
                step({ACTION_KEY: action_name, ARGS_KEY: args}, [ACTION_KEY]),
                step(
                    {ACTION_KEY: action_name, ARGS_KEY: args, SPEAK_KEY: speak},
                    [ACTION_KEY, SPEAK_KEY],
                ),
            ],
        },
    }