def __merge_dict(original_dict: dict, merging_dict: dict):
  # origin: https://stackoverflow.com/a/58742155
  for key, val in original_dict.items():
    if isinstance(val, dict):
      if key in merging_dict and type(merging_dict[key] == dict):
        __merge_dict(original_dict[key], merging_dict[key])
    else:
      if key in merging_dict:
        original_dict[key] = merging_dict[key]

  for key, val in merging_dict.items():
    if not key in original_dict:
      original_dict[key] = val

  return original_dict


def merge_dicts(*args: dict) -> dict:
  final_dict: dict = args[0]
  for index in range(1, len(args)):
    final_dict = __merge_dict(final_dict, args[index])
  return final_dict
