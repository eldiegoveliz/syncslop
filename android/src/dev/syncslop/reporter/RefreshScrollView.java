package dev.syncslop.reporter;

import android.content.Context;
import android.os.Bundle;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewConfiguration;
import android.view.accessibility.AccessibilityNodeInfo;
import android.widget.ScrollView;

final class RefreshScrollView extends ScrollView {
    private final Runnable refresh;
    private final int slop, refreshAction = View.generateViewId();
    private final float threshold;
    private float startX, startY;
    private boolean eligible, pulling;

    RefreshScrollView(Context context, Runnable refresh) {
        super(context);
        this.refresh = refresh;
        slop = ViewConfiguration.get(context).getScaledTouchSlop();
        threshold = 72 * getResources().getDisplayMetrics().density;
    }

    @Override public boolean onInterceptTouchEvent(MotionEvent event) {
        switch (event.getActionMasked()) {
            case MotionEvent.ACTION_DOWN:
                startX = event.getX();
                startY = event.getY();
                eligible = !canScrollVertically(-1);
                pulling = false;
                break;
            case MotionEvent.ACTION_MOVE:
                if (eligible && event.getPointerCount() == 1) {
                    float dy = event.getY() - startY;
                    float dx = Math.abs(event.getX() - startX);
                    if (dy > slop && dy > dx) {
                        pulling = true;
                        return true;
                    }
                    if (dy < -slop || dx > slop) eligible = false;
                }
                break;
            case MotionEvent.ACTION_POINTER_DOWN:
                eligible = false;
                break;
        }
        return super.onInterceptTouchEvent(event);
    }

    @Override public boolean onTouchEvent(MotionEvent event) {
        // ScrollView can be the touch target when a gesture starts over blank space.
        if (!pulling) onInterceptPull(event);
        if (!pulling) return super.onTouchEvent(event);
        int action = event.getActionMasked();
        if (action == MotionEvent.ACTION_UP) {
            pulling = false;
            if (event.getY() - startY >= threshold) refresh.run();
        } else if (action == MotionEvent.ACTION_CANCEL || action == MotionEvent.ACTION_POINTER_DOWN) {
            eligible = pulling = false;
        }
        return true;
    }

    private void onInterceptPull(MotionEvent event) {
        if (eligible && event.getActionMasked() == MotionEvent.ACTION_MOVE && event.getPointerCount() == 1) {
            float dy = event.getY() - startY;
            float dx = Math.abs(event.getX() - startX);
            pulling = dy > slop && dy > dx;
            if (dy < -slop || dx > slop) eligible = false;
        }
    }

    @Override public void onInitializeAccessibilityNodeInfo(AccessibilityNodeInfo info) {
        super.onInitializeAccessibilityNodeInfo(info);
        info.addAction(new AccessibilityNodeInfo.AccessibilityAction(refreshAction, getContext().getString(R.string.refresh_status)));
    }

    @Override public boolean performAccessibilityAction(int action, Bundle arguments) {
        if (action != refreshAction) return super.performAccessibilityAction(action, arguments);
        refresh.run();
        return true;
    }
}
