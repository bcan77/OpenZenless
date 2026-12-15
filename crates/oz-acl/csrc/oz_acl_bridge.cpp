#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <exception>
#include <new>
#include <stdexcept>

#define RTM_NO_DEPRECATION
#define ACL_ON_ASSERT_THROW
#define RTM_ON_ASSERT_THROW
#define FMT_UNICODE 0

#include <acl/core/ansi_allocator.h>
#include <acl/core/compressed_database.h>
#include <acl/core/compressed_tracks.h>
#include <acl/core/iallocator.h>

#include <acl/decompression/database/database.h>
#include <acl/decompression/database/database_settings.h>
#include <acl/decompression/database/null_database_streamer.h>
#include <acl/decompression/decompress.h>
#include <acl/decompression/decompression_settings.h>

using namespace acl;

struct OzAclClipOut {
    float* times;
    int32_t times_count;
    float* values;
    int32_t values_count;
    uint32_t num_transform_tracks;
    uint32_t num_scalar_tracks;
};

namespace {

struct hoyo_database_settings : public default_database_settings {
    static constexpr compressed_tracks_version16 version_supported() {
        return compressed_tracks_version16::any;
    }
};

struct hoyo_transform_decompression_settings : public default_transform_decompression_settings {
    using database_settings_type = hoyo_database_settings;
    static constexpr compressed_tracks_version16 version_supported() {
        return compressed_tracks_version16::any;
    }
};

struct hoyo_scalar_decompression_settings : public default_hoyo_scalar_decompression_settings {
    using database_settings_type = hoyo_database_settings;
    static constexpr compressed_tracks_version16 version_supported() {
        return compressed_tracks_version16::any;
    }
    static constexpr bool skip_initialize_safety_checks() { return true; }
};

constexpr uint32_t QVVF_STRIDE = 10;

struct acl_writer : public track_writer {
    acl_writer(float* values, uint32_t num_transform_tracks, uint32_t num_scalar_tracks)
        : m_values(values)
        , m_num_transform_tracks(num_transform_tracks)
        , m_num_scalar_tracks(num_scalar_tracks)
        , m_frame(0) {}

    void set_frame(uint32_t frame) { m_frame = frame; }

    RTM_FORCE_INLINE void RTM_SIMD_CALL write_rotation(uint32_t track_index, rtm::quatf_arg0 rotation) {
        rtm::quat_store(rotation, &frame_base()[track_index * QVVF_STRIDE]);
    }

    RTM_FORCE_INLINE void RTM_SIMD_CALL write_translation(uint32_t track_index, rtm::vector4f_arg0 translation) {
        rtm::vector_store3(translation, &frame_base()[track_index * QVVF_STRIDE + 4]);
    }

    RTM_FORCE_INLINE void RTM_SIMD_CALL write_scale(uint32_t track_index, rtm::vector4f_arg0 scale) {
        rtm::vector_store3(scale, &frame_base()[track_index * QVVF_STRIDE + 7]);
    }

    RTM_FORCE_INLINE void RTM_SIMD_CALL write_float1(uint32_t track_index, rtm::scalarf_arg0 value) {
        rtm::scalar_store(value, &frame_base()[QVVF_STRIDE * m_num_transform_tracks + track_index]);
    }

private:
    float* frame_base() const { return m_values + frame_stride() * m_frame; }
    size_t frame_stride() const {
        return static_cast<size_t>(QVVF_STRIDE) * m_num_transform_tracks + m_num_scalar_tracks;
    }

    float* m_values;
    uint32_t m_num_transform_tracks;
    uint32_t m_num_scalar_tracks;
    uint32_t m_frame;
};

struct AlignedCopy {
    iallocator& alloc;
    uint8_t* ptr = nullptr;
    size_t size = 0;

    explicit AlignedCopy(iallocator& a) : alloc(a) {}
    ~AlignedCopy() { reset(); }

    void reset() {
        if (ptr != nullptr) {
            alloc.deallocate(ptr, size);
            ptr = nullptr;
            size = 0;
        }
    }

    bool copy_from(const uint8_t* src, int32_t len) {
        reset();
        if (src == nullptr || len <= 0) {
            return true;
        }
        size = static_cast<size_t>(len);
        void* raw = alloc.allocate(size, 16);
        if (raw == nullptr) {
            size = 0;
            return false;
        }
        ptr = static_cast<uint8_t*>(raw);
        std::memcpy(ptr, src, size);
        return true;
    }

    AlignedCopy(const AlignedCopy&) = delete;
    AlignedCopy& operator=(const AlignedCopy&) = delete;
};

static void write_err(char* buf, int32_t len, const char* msg) {
    if (buf == nullptr || len <= 0) {
        return;
    }
    if (msg == nullptr) {
        buf[0] = '\0';
        return;
    }
    std::strncpy(buf, msg, static_cast<size_t>(len - 1));
    buf[len - 1] = '\0';
}

static const compressed_tracks* parse_tracks(const uint8_t* data, size_t size, const char* what) {
    if (data == nullptr || size == 0) {
        return nullptr;
    }
    if (size < 32) {
        throw std::runtime_error(std::string("Truncated ACL ") + what + " header");
    }
    error_result err;
    const compressed_tracks* tracks = make_compressed_tracks(data, &err);
    if (!err.empty() || tracks == nullptr) {
        throw std::runtime_error(std::string("Invalid ACL ") + what + " tracks: " + (err.c_str() ? err.c_str() : ""));
    }
    if (tracks->get_size() > static_cast<uint32_t>(size)) {
        throw std::runtime_error(std::string("ACL ") + what + " blob size exceeds buffer");
    }
    return tracks;
}

}  // namespace

extern "C" {

int32_t oz_acl_decompress_zzz(
    const uint8_t* transform_data,
    int32_t transform_size,
    const uint8_t* scalar_data,
    int32_t scalar_size,
    const uint8_t* db_data,
    int32_t db_size,
    const uint8_t* bulk_data,
    int32_t bulk_size,
    OzAclClipOut* out,
    char* err_buf,
    int32_t err_buf_len) {
    if (out == nullptr) {
        write_err(err_buf, err_buf_len, "Null output struct");
        return -1;
    }
    std::memset(out, 0, sizeof(*out));
    write_err(err_buf, err_buf_len, "");

    acl::ansi_allocator alloc;
    AlignedCopy t_buf(alloc);
    AlignedCopy s_buf(alloc);
    AlignedCopy d_buf(alloc);
    AlignedCopy b_buf(alloc);

    try {
        if (!t_buf.copy_from(transform_data, transform_size) ||
            !s_buf.copy_from(scalar_data, scalar_size) ||
            !d_buf.copy_from(db_data, db_size) ||
            !b_buf.copy_from(bulk_data, bulk_size)) {
            throw std::bad_alloc();
        }

        const compressed_tracks* transform_tracks = parse_tracks(t_buf.ptr, t_buf.size, "transform");
        const compressed_tracks* scalar_tracks = parse_tracks(s_buf.ptr, s_buf.size, "scalar");
        if (transform_tracks == nullptr && scalar_tracks == nullptr) {
            return 0;
        }

        const compressed_database* database = nullptr;
        if (d_buf.ptr != nullptr && d_buf.size > 0) {
            if (d_buf.size < 64) {
                throw std::runtime_error("Truncated ACL database header");
            }
            error_result err;
            database = make_compressed_database(d_buf.ptr, &err);
            if (!err.empty() || database == nullptr) {
                database = nullptr;
            } else if (database->get_size() > static_cast<uint32_t>(d_buf.size)) {
                database = nullptr;
            }
        }

        const bool inline_bulk = database != nullptr && database->is_bulk_data_inline();
        const uint8_t* bulk = nullptr;
        uint32_t medium_size = 0;
        uint32_t low_size = 0;

        if (database != nullptr && !inline_bulk) {
            int64_t available = 0;
            if (b_buf.ptr != nullptr && b_buf.size > 0) {
                bulk = b_buf.ptr;
                available = static_cast<int64_t>(b_buf.size);
            } else {
                bulk = add_offset_to_ptr<const uint8_t>(d_buf.ptr, database->get_size());
                available = static_cast<int64_t>(d_buf.size) - static_cast<int64_t>(database->get_size());
            }
            medium_size = database->get_bulk_data_size(quality_tier::medium_importance);
            low_size = database->get_bulk_data_size(quality_tier::lowest_importance);
            const uint64_t needed = static_cast<uint64_t>(align_to(medium_size, 4)) + low_size;
            if (available <= 0 || needed > static_cast<uint64_t>(available)) {
                bulk = nullptr;
                medium_size = 0;
                low_size = 0;
            }
        }

        const bool use_streamed_database = bulk != nullptr && (medium_size != 0 || low_size != 0);
        const uint8_t* safe_bulk = bulk != nullptr ? bulk : reinterpret_cast<const uint8_t*>(&medium_size);
        null_database_streamer medium_streamer(safe_bulk, medium_size);
        null_database_streamer low_streamer(
            medium_size != 0 ? safe_bulk + align_to(medium_size, 4) : safe_bulk,
            low_size);
        database_context<hoyo_database_settings> database_ctx;

        if (inline_bulk) {
            database_ctx.initialize(alloc, *database);
        } else if (use_streamed_database) {
            database_ctx.initialize(alloc, *database, medium_streamer, low_streamer);
            if (medium_size != 0) {
                database_ctx.stream_in(quality_tier::medium_importance);
            }
            if (low_size != 0) {
                database_ctx.stream_in(quality_tier::lowest_importance);
            }
        }

        if (((transform_tracks && transform_tracks->has_database()) ||
             (scalar_tracks && scalar_tracks->has_database())) &&
            !database_ctx.is_initialized()) {
            throw std::runtime_error("Required ACL database could not be initialized");
        }

        decompression_context<hoyo_transform_decompression_settings> transform_ctx;
        if (transform_tracks != nullptr) {
            if (transform_tracks->has_database() && database_ctx.is_initialized()) {
                transform_ctx.initialize(*transform_tracks, database_ctx);
            } else {
                transform_ctx.initialize(*transform_tracks);
            }
        }

        decompression_context<hoyo_scalar_decompression_settings> scalar_ctx;
        if (scalar_tracks != nullptr) {
            if (scalar_tracks->has_database() && database_ctx.is_initialized()) {
                scalar_ctx.initialize(*scalar_tracks, database_ctx);
            } else {
                scalar_ctx.initialize(*scalar_tracks);
            }
        }

        float step = 0.0f;
        int32_t times_count = 0;
        uint32_t num_transform_tracks = 0;
        uint32_t num_scalar_tracks = 0;

        if (transform_ctx.is_initialized()) {
            const uint32_t num_samples = transform_tracks->get_num_samples_per_track();
            num_transform_tracks = transform_tracks->get_num_tracks();
            times_count = static_cast<int32_t>(num_samples);
            step = rtm::scalar_reciprocal(transform_tracks->get_sample_rate());
        }
        if (scalar_tracks != nullptr) {
            const uint32_t num_samples = scalar_tracks->get_num_samples_per_track();
            num_scalar_tracks = scalar_tracks->get_num_tracks();
            if (times_count == 0) {
                times_count = static_cast<int32_t>(num_samples);
            }
            if (step == 0.0f) {
                step = rtm::scalar_reciprocal(scalar_tracks->get_sample_rate());
            }
        }

        if (transform_tracks && scalar_tracks &&
            (transform_tracks->get_num_samples_per_track() != scalar_tracks->get_num_samples_per_track() ||
             transform_tracks->get_sample_rate() != scalar_tracks->get_sample_rate())) {
            throw std::runtime_error("Transform and scalar sampling grids differ");
        }

        const size_t stride = static_cast<size_t>(QVVF_STRIDE) * num_transform_tracks + num_scalar_tracks;
        const size_t values_count_sz = stride * static_cast<size_t>(times_count);
        if (times_count <= 0 || values_count_sz == 0) {
            return 0;
        }

        float* times_ptr = static_cast<float*>(std::malloc(sizeof(float) * static_cast<size_t>(times_count)));
        float* values_ptr = static_cast<float*>(std::malloc(sizeof(float) * values_count_sz));
        if (times_ptr == nullptr || values_ptr == nullptr) {
            std::free(times_ptr);
            std::free(values_ptr);
            throw std::bad_alloc();
        }
        std::memset(values_ptr, 0, sizeof(float) * values_count_sz);
        for (int32_t sample_index = 0; sample_index < times_count; ++sample_index) {
            times_ptr[sample_index] = static_cast<float>(sample_index) * step;
        }

        acl_writer writer(values_ptr, num_transform_tracks, num_scalar_tracks);
        if (transform_ctx.is_initialized()) {
            try {
                for (int32_t sample_index = 0; sample_index < times_count; ++sample_index) {
                    writer.set_frame(static_cast<uint32_t>(sample_index));
                    transform_ctx.seek(times_ptr[sample_index], sample_rounding_policy::none);
                    transform_ctx.decompress_tracks(writer);
                }
            } catch (const std::exception& e) {
                write_err(err_buf, err_buf_len, e.what());
            }
        }

        if (scalar_ctx.is_initialized()) {
            try {
                for (int32_t sample_index = 0; sample_index < times_count; ++sample_index) {
                    writer.set_frame(static_cast<uint32_t>(sample_index));
                    scalar_ctx.seek(times_ptr[sample_index], sample_rounding_policy::none);
                    scalar_ctx.decompress_tracks(writer);
                }
            } catch (const std::exception& e) {
                write_err(err_buf, err_buf_len, e.what());
            }
        }

        out->times = times_ptr;
        out->times_count = times_count;
        out->values = values_ptr;
        out->values_count = static_cast<int32_t>(values_count_sz);
        out->num_transform_tracks = num_transform_tracks;
        out->num_scalar_tracks = num_scalar_tracks;
        return 0;
    } catch (const std::exception& e) {
        write_err(err_buf, err_buf_len, e.what());
        return -1;
    } catch (...) {
        write_err(err_buf, err_buf_len, "Unknown ACL native decompression exception");
        return -1;
    }
}

void oz_acl_free_clip(OzAclClipOut* out) {
    if (out == nullptr) {
        return;
    }
    std::free(out->times);
    std::free(out->values);
    std::memset(out, 0, sizeof(*out));
}

}  // extern "C"
