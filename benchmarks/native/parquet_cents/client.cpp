#include "../arrow_borrowed_window/arrow_window.h"
#include "../parquet_zone_count/file_report.h"
#ifndef PARQUET_CENTS_CPP_ONLY
#include "cents.h"
#endif
#include "reference.h"

#include <arrow/io/file.h>
#include <arrow/record_batch.h>
#include <parquet/arrow/reader.h>
#include <parquet/arrow/schema.h>
#include <parquet/file_reader.h>

#include <algorithm>
#include <array>
#include <charconv>
#include <iostream>
#include <numeric>
#include <string>

static constexpr std::array<std::string_view,2> columns{"PULocationID", "total_amount"};

static arrow::Result<std::vector<int>> physical_columns(const parquet::arrow::FileReader& file) {
    std::vector<int> indices(columns.size(), -1);
    constexpr std::array<arrow::Type::type,2> types{arrow::Type::INT32,arrow::Type::DOUBLE};
    for (const auto& field : file.manifest().schema_fields) {
        for (size_t index=0; index<columns.size(); ++index) {
            if (field.field->name() == columns[index]) {
                if (indices[index] >= 0 || !field.is_leaf() || field.field->type()->id() != types[index]) {
                    return arrow::Status::Invalid("expected one top-level column of the required type: ", columns[index]);
                }
                indices[index] = field.column_index;
            }
        }
    }
    if (std::find(indices.begin(),indices.end(),-1) != indices.end()) {
        return arrow::Status::Invalid("need PULocationID:int32 and total_amount:double");
    }
    return indices;
}

static arrow::Result<Totals> scan(const std::shared_ptr<arrow::io::ReadableFile>& input,
                                 int64_t batch_rows, bool reference) {
    parquet::ReaderProperties native;
    native.set_page_checksum_verification(true);
    parquet::arrow::FileReaderBuilder builder;
    ARROW_RETURN_NOT_OK(builder.Open(input, native));
    ARROW_ASSIGN_OR_RAISE(auto file,builder.Build());
    ARROW_ASSIGN_OR_RAISE(auto indices,physical_columns(*file));
    const auto meta=file->parquet_reader()->metadata();
    const int64_t expected=meta->num_rows();
    if (expected < 0) return arrow::Status::Invalid("negative row count");
    std::vector<int> groups(meta->num_row_groups());
    std::iota(groups.begin(),groups.end(),0);
    file->set_batch_size(batch_rows);
    ARROW_ASSIGN_OR_RAISE(auto reader,file->GetRecordBatchReader(groups,indices));

    std::array<Totals,2> banks{};
    size_t current=0;
    int64_t completed=0;
    for (;;) {
        std::shared_ptr<arrow::RecordBatch> batch;
        const auto read=reader->ReadNext(&batch);
        if (!read.ok()) return read.WithMessage("projected read after ", completed, " rows: ",read.message());
        if (!batch) break;
        const int a=batch->schema()->GetFieldIndex("PULocationID");
        const int b=batch->schema()->GetFieldIndex("total_amount");
        const int64_t rows=batch->num_rows();
        if (batch->num_columns()!=2 || a<0 || b<0 || batch->column(a)->type_id()!=arrow::Type::INT32 ||
            batch->column(b)->type_id()!=arrow::Type::DOUBLE || rows<0 || rows>batch_rows || rows>expected-completed ||
            batch->column(a)->length()!=rows || batch->column(b)->length()!=rows) {
            return arrow::Status::Invalid("inconsistent projection");
        }
        const auto& zones=static_cast<const arrow::Int32Array&>(*batch->column(a));
        const auto& totals=static_cast<const arrow::DoubleArray&>(*batch->column(b));
        const auto zone=get_window(zones,MZ_MAX_BATCH);
        const auto amount=get_window(totals,MZ_MAX_BATCH);
        const auto& before=banks[current];
        auto& after=banks[1-current];
#ifdef PARQUET_CENTS_CPP_ONLY
        (void)reference;
        const int rc=reference_batch(zone,amount,before,after);
#else
        const int rc=reference ? reference_batch(zone,amount,before,after) :
            parquet_total_cents_batch(zone.values,zone.value_bytes,zone.validity,zone.bitmap_bytes,zone.origin,
                                      amount.values,amount.value_bytes,amount.validity,amount.bitmap_bytes,amount.origin,
                                      size_t(rows),before.data(),before.size(),after.data(),after.size());
#endif
        if (rc>0) {
            return arrow::Status::Invalid(rc%2 ? "PULocationID outside 1–265 at row " :
                                             "total_amount cannot fit finite signed cents at row ",
                                          completed + rc/2);
        }
        if (rc!=0) return arrow::Status::Invalid("invalid count ranges or exhausted counters");
        current=1-current;
        completed+=rows;
    }
    if (completed!=expected) return arrow::Status::Invalid("projected row count differs from metadata");
    ARROW_RETURN_NOT_OK(reader->Close());
    return banks[current];
}

static std::string integer_string(uint64_t high, uint64_t low) {
    const bool negative=(high>>63)!=0;
    const UInt128 bits=(UInt128(high)<<64) | low;
    UInt128 magnitude=negative ? UInt128(0)-bits : bits;
    std::string out;
    do {
        out.push_back(char('0' + magnitude%10));
        magnitude/=10;
    } while (magnitude!=0);
    if (negative) out.push_back('-');
    std::reverse(out.begin(),out.end());
    return out;
}

static std::string format(const Totals& totals) {
    std::string out="location_id,trips,known_totals,total_cents\n";
    const auto append=[&](size_t zone, std::string identifier) {
        const auto stats=get_zone(totals,zone);
        if (stats.trips==0) return;
        out+=identifier+','+std::to_string(stats.trips)+','+std::to_string(stats.observed)+','+
            integer_string(stats.hi,stats.lo)+'\n';
    };
    for (size_t zone=1; zone<=MZ_MAX_ZONE; ++zone) append(zone,std::to_string(zone));
    append(0,"NULL");
    return out;
}

int main(int argc,char** argv) {
    int position=1;
    bool reference=false;
    int64_t batch_rows=MZ_MAX_BATCH;
    if (position<argc && std::string_view(argv[position])=="--reference") {
        ++position;
        reference=true;
    }
    if (position+1<argc && std::string_view(argv[position])=="--batch-size") {
        const std::string_view size(argv[position+1]);
        const auto parsed=std::from_chars(size.begin(),size.end(),batch_rows);
        if (parsed.ec!=std::errc{} || parsed.ptr!=size.end() || batch_rows<1 || batch_rows>MZ_MAX_BATCH) {
            std::cerr << "invalid batch size\n";
            return 64;
        }
        position+=2;
    }
    if (argc-position!=2) {
        std::cerr << "usage: parquet-zone-cents [--reference] [--batch-size N] INPUT OUTPUT\n";
        return 64;
    }
    const int fd=open(argv[position],O_RDONLY|O_NONBLOCK|O_CLOEXEC);
    if (fd<0) {
        std::cerr << "cannot open input\n";
        return 65;
    }
    struct stat info{};
    if (fstat(fd,&info)<0 || !S_ISREG(info.st_mode)) {
        (void)close(fd);
        std::cerr << "input must be a regular file\n";
        return 65;
    }
    auto input=arrow::io::ReadableFile::Open(fd);
    if (!input.ok()) {
        std::cerr << input.status() << '\n';
        return 65;
    }
    Totals totals;
    try {
        auto result=scan(*input,batch_rows,reference);
        if (!result.ok()) {
            std::cerr << result.status() << '\n';
            return 65;
        }
        const auto closed=(*input)->Close();
        if (!closed.ok()) {
            std::cerr << closed << '\n';
            return 65;
        }
        totals=*result;
    } catch (const std::exception& reason) {
        std::cerr << reason.what() << '\n';
        return 65;
    }
    try {
        publish(argv[position+1],info,format(totals));
    } catch (const std::exception& reason) {
        std::cerr << reason.what() << '\n';
        return 74;
    }
    return 0;
}
