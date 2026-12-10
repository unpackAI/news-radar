"""Remove duplicate article bodies from the dashboard's compact response."""


def compact_dashboard(snapshot):
    items = snapshot["items"]
    by_url = {item["url"]: (index, without_score(item)) for index, item in enumerate(items)}

    def reference(item):
        match = by_url.get(item["url"])
        if match and "rank_score" in item and match[1] == without_score(item):
            return [match[0], item["rank_score"]]
        return item

    return {
        **snapshot,
        "top_stories": [reference(item) for item in snapshot["top_stories"]],
        "top_weekly_stories": [reference(item) for item in snapshot["top_weekly_stories"]],
    }


def without_score(item):
    return {key: value for key, value in item.items() if key != "rank_score"}
