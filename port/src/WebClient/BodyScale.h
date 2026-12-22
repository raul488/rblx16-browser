// R15 body scaling maths, engine-free so port/tools/test_body_scale.cpp can
// check it natively.
#pragma once

#include <cmath>
#include <cstdlib>
#include <string>

namespace rblx2016 {

struct Scale3 { float x, y, z; };

// The avatar editor's sliders, with the site's ranges and defaults.
struct BodyScale {
    float height, width, head, proportion, bodyType;
    BodyScale() : height(1), width(1), head(1), proportion(0), bodyType(0) {}
    bool isDefault() const {
        return height == 1 && width == 1 && head == 1 && bodyType == 0;
    }
};

// "height,width,head,proportion,bodytype". A missing or unreadable number keeps
// its default; anything out of range is clamped.
inline BodyScale parseBodyScale(const std::string& value) {
    BodyScale scale;
    float* fields[] = {&scale.height, &scale.width, &scale.head, &scale.proportion, &scale.bodyType};
    static const float range[5][2] = {{0.9f, 1.05f}, {0.7f, 1.0f}, {0.95f, 1.0f}, {0.0f, 1.0f}, {0.0f, 1.0f}};
    size_t pos = 0;
    for (int i = 0; i < 5 && pos <= value.size(); ++i) {
        size_t end = value.find(',', pos);
        if (end == std::string::npos) end = value.size();
        const std::string field = value.substr(pos, end - pos);
        pos = end + 1;
        char* parsed = 0;
        const float v = std::strtof(field.c_str(), &parsed);
        if (field.empty() || *parsed || !std::isfinite(v)) continue;
        *fields[i] = v < range[i][0] ? range[i][0] : v > range[i][1] ? range[i][1] : v;
    }
    return scale;
}

// Scale of one R15 part; parts not listed (HumanoidRootPart included) keep 1.
inline Scale3 limbScale(const BodyScale& s, const std::string& part) {
    // Rthro "Normal" and "Slender" proportions, per limb.
    static const struct { const char* name; Scale3 normal, slender; } table[] = {
        {"Head",       {0.942f, 0.942f, 0.942f}, {0.896f, 0.942f, 0.896f}},
        {"UpperTorso", {1.033f, 1.310f, 1.140f}, {0.905f, 1.204f, 1.013f}},
        {"LowerTorso", {1.033f, 1.309f, 1.140f}, {0.986f, 1.004f, 1.013f}},
        {"UpperArm",   {1.129f, 1.342f, 1.132f}, {1.004f, 1.208f, 1.006f}},
        {"LowerArm",   {1.129f, 1.342f, 1.132f}, {1.004f, 1.208f, 1.006f}},
        {"Hand",       {1.066f, 1.174f, 1.231f}, {0.948f, 1.174f, 1.094f}},
        {"UpperLeg",   {1.023f, 1.506f, 1.023f}, {0.976f, 1.401f, 0.909f}},
        {"LowerLeg",   {1.023f, 1.506f, 1.023f}, {0.976f, 1.301f, 0.909f}},
        {"Foot",       {1.079f, 1.267f, 1.129f}, {1.030f, 1.133f, 1.004f}},
    };
    const size_t side = part.compare(0, 4, "Left") == 0 ? 4 : part.compare(0, 5, "Right") == 0 ? 5 : 0;
    for (size_t i = 0; i < sizeof(table) / sizeof(table[0]); ++i) {
        if (part.compare(side, std::string::npos, table[i].name) != 0) continue;
        const Scale3& n = table[i].normal;
        const Scale3& t = table[i].slender;
        const float p = s.proportion, b = s.bodyType;
        Scale3 r = {1 + (n.x + (t.x - n.x) * p - 1) * b,
                    1 + (n.y + (t.y - n.y) * p - 1) * b,
                    1 + (n.z + (t.z - n.z) * p - 1) * b};
        if (i == 0) {  // the head ignores height and width
            r.x *= s.head; r.y *= s.head; r.z *= s.head;
        } else {
            r.x *= s.width;
            r.y *= s.height;
            r.z *= 1 + (s.width - 1) / 2;  // depth follows half the width
        }
        return r;
    }
    Scale3 one = {1, 1, 1};
    return one;
}

// The stock foot mesh ends .059 below its part centre, and HipHeight 1.85 rests
// it .018 into the floor: this is the sole depth that gives exactly 1.85.
const float kStockSoleOffset = 0.0406f;

// HipHeight that stands the sole on the floor. footY and soleOffset are the
// foot centre (relative to the root part, at rest) and the depth below it; the
// engine adds half the root part's height to HipHeight itself.
inline float hipHeightFor(float footY, float soleOffset, float rootHeight) {
    return soleOffset - footY - rootHeight * 0.5f;
}

}  // namespace rblx2016
