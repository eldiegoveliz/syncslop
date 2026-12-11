package dev.syncslop.reporter;

import org.json.JSONArray;
import org.json.JSONObject;

/** Run on a JVM with Android JSON. No device credentials or real files. */
public final class DeletionReviewTest {
    private static final String SHA = String.format("%064d", 1);
    public static void main(String[] args) throws Exception {
        final int[] posts = {0};
        final boolean[] changed = {false};
        DeletionReview.Transport server = (route, request) -> {
            if (route.endsWith("/approve")) {
                posts[0]++;
                if (!request.getString("plan_id").equals(request.getString("confirm"))
                        || !SHA.equals(request.getString("plan_sha256"))) throw new AssertionError();
                return new JSONObject().put("approved", true);
            }
            int offset = request.getInt("offset");
            return new JSONObject().put("collection", "camera.roll").put("plan_id", changed[0] ? "two" : "one")
                    .put("plan_sha256", SHA).put("approved", false).put("total", 2)
                    .put("next_offset", offset == 0 ? Integer.valueOf(1) : JSONObject.NULL)
                    .put("deletions", new JSONArray().put(new JSONObject().put("device","phone")
                            .put("kind","file").put("path","photo" + offset + ".jpg")));
        };
        DeletionReview review = new DeletionReview(server, "camera.roll");
        review.next();
        if (review.canApprove()) throw new AssertionError("Only first page reviewed");
        review.next();
        changed[0] = true;
        try { review.approve(); throw new AssertionError("Accepted stale review"); }
        catch (DeletionReview.Changed expected) { }
        if (posts[0]!=0) throw new AssertionError("Submitted stale plan");
        review = new DeletionReview(server, "camera.roll");
        review.next(); review.next(); review.approve();
        if (posts[0]!=1 || review.canApprove()) throw new AssertionError("Repeated approval");
        String url = "http://127.0.0.1:8472/#ticket=" + SHA + "&view=recovery";
        EmbeddedOrigin local = EmbeddedOrigin.peer(url);
        if (!local.allows("http://127.0.0.1:8472/api/status") || local.allows("http://127.0.0.1:8473/")
                || local.allows("file:///tmp/link") || local.allows("https://example.invalid/")) throw new AssertionError();
        System.out.println("Passed pagination, stale plan, confirmation, one-use submission and origin isolation");
    }
}
