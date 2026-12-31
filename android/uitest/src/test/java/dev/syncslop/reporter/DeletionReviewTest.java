package dev.syncslop.reporter;

import org.json.JSONArray;
import org.json.JSONObject;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.annotation.Config;
import static org.junit.Assert.*;

/** Approving deletions against a fake server: only the complete, current list can be approved, once. */
@RunWith(RobolectricTestRunner.class)
@Config(sdk = 34)
public class DeletionReviewTest {
    private static final String SHA = String.format("%064d", 1);
    private String plan = "one";
    private int approvals;

    private DeletionReview review() {
        return new DeletionReview((route, request) -> {
            if (route.endsWith("/approve")) {
                approvals++;
                assertEquals(plan, request.getString("plan_id"));
                assertEquals(plan, request.getString("confirm"));
                assertEquals(SHA, request.getString("plan_sha256"));
                return new JSONObject().put("approved", true);
            }
            int offset = request.getInt("offset");
            return new JSONObject().put("collection", "camera.roll").put("plan_id", plan)
                    .put("plan_sha256", SHA).put("approved", false).put("total", 2)
                    .put("next_offset", offset == 0 ? Integer.valueOf(1) : JSONObject.NULL)
                    .put("deletions", new JSONArray().put(new JSONObject().put("device", "phone")
                            .put("kind", "file").put("path", "photo" + offset + ".jpg")));
        }, "camera.roll");
    }

    @Test public void approvalNeedsEveryPageAndWorksOnce() throws Exception {
        DeletionReview review = review();
        review.next();
        assertFalse("only the first page was reviewed", review.canApprove());
        review.next();
        assertTrue(review.canApprove());
        review.approve();
        assertEquals(1, approvals);
        assertFalse(review.canApprove());
    }

    @Test public void planChangedAfterTheReviewIsNotApproved() throws Exception {
        DeletionReview review = review();
        review.next();
        review.next();
        plan = "two";
        assertThrows(DeletionReview.Changed.class, review::approve);
        assertEquals(0, approvals);
    }
}
