package dev.syncslop.reporter;

import android.graphics.Canvas;
import android.graphics.ColorFilter;
import android.graphics.LinearGradient;
import android.graphics.Outline;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.PixelFormat;
import android.graphics.Rect;
import android.graphics.RectF;
import android.graphics.Shader;
import android.graphics.drawable.Drawable;

/**
 * Liquid glass pill from DESIGN.md: translucent fill, 140° rim, top sheen and an outside shadow.
 * Android has no blur behind a view, so the glass shows content through it without blurring it.
 * The shadow is drawn outside the bounds; parents must not clip children.
 */
final class GlassDrawable extends Drawable {
    private static final int INK = 0x18202A;

    private final boolean dark;
    private final float density;
    private final Paint fill = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint inner = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint sheen = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint rim = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint ring = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint farShadow = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint nearShadow = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path shape = new Path();
    private final RectF box = new RectF();
    private final RectF edge = new RectF();
    private final RectF highlight = new RectF();

    GlassDrawable(MainActivity activity) {
        dark = activity.appearance.dark;
        density = activity.getResources().getDisplayMetrics().density;
        rim.setStyle(Paint.Style.STROKE);
        rim.setStrokeWidth(1.5f * density);
        ring.setStyle(Paint.Style.STROKE);
        ring.setStrokeWidth(.5f * density);
        ring.setColor(alpha(INK, .14f));
        // CSS box-shadow blur is about twice the Gaussian sigma; Android's radius is about 1.7 sigma.
        farShadow.setColor(0xff000000);
        nearShadow.setColor(0xff000000);
        if (dark) {
            farShadow.setShadowLayer(24 * density, 0, 8 * density, alpha(0, .55f));
        } else {
            farShadow.setShadowLayer(27 * density, 0, 12 * density, alpha(INK, .22f));
            nearShadow.setShadowLayer(5 * density, 0, 2 * density, alpha(INK, .12f));
        }
    }

    private static int alpha(int rgb, float opacity) {
        return Math.round(opacity * 255) << 24 | (rgb & 0xffffff);
    }

    @Override protected void onBoundsChange(Rect bounds) {
        box.set(bounds);
        float radius = box.height() / 2;
        shape.reset();
        shape.addRoundRect(box, radius, radius, Path.Direction.CW);
        float top = box.top, bottom = box.bottom, height = box.height();

        fill.setShader(dark ? null : new LinearGradient(0, top, 0, bottom,
                alpha(0xffffff, .34f), alpha(0xe2e7ee, .22f), Shader.TileMode.CLAMP));
        if (dark) fill.setColor(alpha(0x282c34, .18f));

        // Inset glow: light from above, faint shade below.
        inner.setShader(new LinearGradient(0, top, 0, bottom,
                dark ? new int[]{alpha(0xffffff, .05f), 0, 0, alpha(0xffffff, .03f)}
                        : new int[]{alpha(0xffffff, .7f), 0, 0, alpha(INK, .07f)},
                new float[]{0, .32f, .68f, 1}, Shader.TileMode.CLAMP));

        highlight.set(box.left + box.width() * .1f, top + 2 * density,
                box.right - box.width() * .1f, top + 2 * density + height * .45f);
        sheen.setShader(new LinearGradient(0, highlight.top, 0, highlight.bottom,
                alpha(0xffffff, dark ? .16f : .5f), 0, Shader.TileMode.CLAMP));

        float half = rim.getStrokeWidth() / 2;
        edge.set(box.left + half, top + half, box.right - half, bottom - half);
        // CSS linear-gradient(140deg): the line runs toward 140° clockwise from up, through the center.
        double angle = Math.toRadians(140);
        float dx = (float) Math.sin(angle), dy = (float) -Math.cos(angle);
        float length = Math.abs(box.width() * dx) + Math.abs(height * dy);
        float cx = box.centerX(), cy = box.centerY();
        rim.setShader(new LinearGradient(cx - dx * length / 2, cy - dy * length / 2, cx + dx * length / 2, cy + dy * length / 2,
                dark ? new int[]{alpha(0xffffff, .55f), alpha(0xffffff, .06f), alpha(0xffffff, .02f), alpha(0xffffff, .35f)}
                        : new int[]{0xffffffff, alpha(INK, .16f), alpha(INK, .22f), alpha(0xffffff, .9f)},
                dark ? new float[]{0, .38f, .62f, 1} : new float[]{0, .34f, .66f, 1}, Shader.TileMode.CLAMP));
    }

    @Override public void draw(Canvas canvas) {
        if (box.isEmpty()) return;
        float radius = box.height() / 2;
        canvas.save();
        canvas.clipOutPath(shape);
        canvas.drawPath(shape, farShadow);
        if (!dark) canvas.drawPath(shape, nearShadow);
        canvas.restore();

        canvas.save();
        canvas.clipPath(shape);
        canvas.drawRect(box, fill);
        canvas.drawRect(box, inner);
        float sheenRadius = highlight.height() / 2;
        canvas.drawRoundRect(highlight, sheenRadius, sheenRadius, sheen);
        canvas.restore();

        if (!dark) canvas.drawRoundRect(box, radius, radius, ring);
        float edgeRadius = edge.height() / 2;
        canvas.drawRoundRect(edge, edgeRadius, edgeRadius, rim);
    }

    @Override public void getOutline(Outline outline) {
        outline.setRoundRect(getBounds(), getBounds().height() / 2f);
        outline.setAlpha(0);
    }

    @Override public void setAlpha(int alpha) { }

    @Override public void setColorFilter(ColorFilter filter) { }

    @Override public int getOpacity() { return PixelFormat.TRANSLUCENT; }
}
