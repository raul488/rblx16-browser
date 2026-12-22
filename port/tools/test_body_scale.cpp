// Self-check for the R15 scaling maths:
//   g++ -std=c++11 port/tools/test_body_scale.cpp -o /tmp/test_body_scale && /tmp/test_body_scale
#undef NDEBUG
#include <cassert>
#include <cstdio>

#include "../src/WebClient/BodyScale.h"

using namespace rblx2016;

static bool near(float a, float b) { return std::fabs(a - b) < 1e-4f; }
static bool near(Scale3 s, float x, float y, float z) { return near(s.x, x) && near(s.y, y) && near(s.z, z); }

int main() {
    // defaults change nothing
    const BodyScale d = parseBodyScale("1,1,1,0,0");
    assert(d.isDefault() && BodyScale().isDefault());
    assert(near(limbScale(d, "UpperTorso"), 1, 1, 1) && near(limbScale(d, "Head"), 1, 1, 1));

    // out of range clamps to the site's limits, both ends
    const BodyScale lo = parseBodyScale("-5,0,0,-1,-1");
    assert(near(lo.height, 0.9f) && near(lo.width, 0.7f) && near(lo.head, 0.95f));
    assert(lo.proportion == 0 && lo.bodyType == 0);
    const BodyScale hi = parseBodyScale("9,9,9,9,9");
    assert(near(hi.height, 1.05f) && hi.width == 1 && hi.head == 1 && hi.proportion == 1 && hi.bodyType == 1);

    // garbage, NaN, infinity and missing fields keep the default
    assert(parseBodyScale("").isDefault() && parseBodyScale("nan,inf,x,1x,").isDefault());
    assert(near(parseBodyScale("0.95").height, 0.95f) && parseBodyScale("0.95").width == 1);

    // minimum: width .7 gives depth .85; the head follows only the head slider
    assert(near(limbScale(lo, "LeftUpperArm"), 0.7f, 0.9f, 0.85f));
    assert(near(limbScale(lo, "Head"), 0.95f, 0.95f, 0.95f));
    assert(near(limbScale(lo, "HumanoidRootPart"), 1, 1, 1) && near(limbScale(lo, "Handle"), 1, 1, 1));

    // maximum: Slender table times height and width; "Normal" at proportion 0
    assert(near(limbScale(hi, "RightLowerLeg"), 0.976f, 1.301f * 1.05f, 0.909f));
    assert(near(limbScale(hi, "Head"), 0.896f, 0.942f, 0.896f));
    assert(near(limbScale(parseBodyScale("1,1,1,0,1"), "LeftFoot"), 1.079f, 1.267f, 1.129f));
    assert(near(limbScale(parseBodyScale("1,1,1,0.5,1"), "LowerTorso"), 1.0095f, 1.1565f, 1.0765f));

    // the stock rig keeps HipHeight 1.85 (foot centre 2.3094 under a 1-stud root)
    assert(near(hipHeightFor(-2.3094f, kStockSoleOffset, 1), 1.85f));

    std::puts("body scale ok");
    return 0;
}
