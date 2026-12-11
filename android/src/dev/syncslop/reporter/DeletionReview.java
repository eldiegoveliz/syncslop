package dev.syncslop.reporter;

import java.io.IOException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** A review is bound to one immutable plan, including across page requests. */
final class DeletionReview {
    interface Transport { JSONObject post(String route, JSONObject value) throws Exception; }
    static final class Changed extends IOException { }
    static final class Entry {
        final String path, device, kind;
        Entry(JSONObject value) throws JSONException {
            path = text(value, "path"); device = text(value, "device"); kind = text(value, "kind");
        }
    }
    static final class Page {
        final String collection, id, sha256;
        final int offset, total, next;
        final boolean approved;
        final List<Entry> entries;
        Page(JSONObject value, String wanted, int offset) throws JSONException {
            collection = text(value, "collection"); id = text(value, "plan_id");
            sha256 = text(value, "plan_sha256");
            if (!wanted.equals(collection) || !sha256.matches("[0-9a-f]{64}")) throw invalid();
            this.offset = offset;
            total = integer(value.get("total"));
            Object approval = value.get("approved");
            if (!(approval instanceof Boolean)) throw invalid();
            approved = (Boolean) approval;
            JSONArray rows = value.getJSONArray("deletions");
            if (offset < 0 || offset > total || rows.length() > total - offset) throw invalid();
            List<Entry> parsed = new ArrayList<>();
            for (int i = 0; i < rows.length(); i++) parsed.add(new Entry(rows.getJSONObject(i)));
            entries = Collections.unmodifiableList(parsed);
            Object following = value.get("next_offset");
            next = following == JSONObject.NULL ? -1 : integer(following);
            int end = offset + entries.size();
            if (next == -1 ? end != total : entries.isEmpty() || next != end || next >= total) throw invalid();
        }
        boolean samePlan(Page other) {
            return collection.equals(other.collection) && id.equals(other.id) && sha256.equals(other.sha256)
                    && total == other.total && approved == other.approved;
        }
    }

    private final Transport transport;
    final String collection;
    private final List<Page> pages = new ArrayList<>();
    private boolean valid = true, submitted;

    DeletionReview(Transport transport, String collection) {
        this.transport = transport; this.collection = collection;
    }
    static List<String> collections(JSONObject value) throws JSONException {
        JSONArray names = value.getJSONArray("collections");
        List<String> result = new ArrayList<>();
        for (int i = 0; i < names.length(); i++) {
            Object name = names.get(i);
            if (!(name instanceof String) || !((String) name).matches("[a-z0-9][a-z0-9_.-]{0,63}")
                    || result.contains(name)) throw invalid();
            result.add((String) name);
        }
        return result;
    }
    List<Page> pages() { return Collections.unmodifiableList(pages); }
    Page first() { return pages.get(0); }
    boolean canApprove() {
        return valid && !submitted && !pages.isEmpty() && !first().approved && first().total > 0
                && pages.get(pages.size() - 1).next == -1;
    }
    void next() throws Exception {
        if (!valid || submitted) throw new Changed();
        int offset = pages.isEmpty() ? 0 : pages.get(pages.size() - 1).next;
        if (offset < 0) throw new IllegalStateException("All pages have been loaded");
        Page page = fetch(offset);
        if (!pages.isEmpty() && !first().samePlan(page)) { valid = false; throw new Changed(); }
        pages.add(page);
    }
    private Page fetch(int offset) throws Exception {
        return new Page(transport.post("/api/device/deletions/review", new JSONObject()
                .put("collection", collection).put("offset", offset)), collection, offset);
    }
    void approve() throws Exception {
        if (!canApprove()) throw new Changed();
        // A failed or interrupted submission requires a fresh review, never an automatic retry.
        submitted = true;
        Page bound = first(), current = fetch(0);
        if (!bound.samePlan(current)) { valid = false; throw new Changed(); }
        JSONObject result = transport.post("/api/device/deletions/approve", new JSONObject()
                .put("collection", collection).put("plan_id", bound.id).put("plan_sha256", bound.sha256)
                .put("confirm", bound.id));
        if (!Boolean.TRUE.equals(result.opt("approved"))) throw invalid();
    }
    private static String text(JSONObject value, String key) throws JSONException {
        Object text = value.get(key);
        if (!(text instanceof String) || ((String) text).isEmpty()) throw invalid();
        return (String) text;
    }
    private static int integer(Object value) throws JSONException {
        if (!(value instanceof Integer || value instanceof Long) || ((Number) value).longValue() < 0
                || ((Number) value).longValue() > Integer.MAX_VALUE) throw invalid();
        return ((Number) value).intValue();
    }
    private static JSONException invalid() { return new JSONException("Invalid deletion review response"); }
}
