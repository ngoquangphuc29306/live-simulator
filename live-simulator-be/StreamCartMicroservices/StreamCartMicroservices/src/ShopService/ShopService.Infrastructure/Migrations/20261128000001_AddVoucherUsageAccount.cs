using System;
using Microsoft.EntityFrameworkCore.Infrastructure;
using Microsoft.EntityFrameworkCore.Migrations;
using ShopService.Infrastructure.Data;

#nullable disable

namespace ShopService.Infrastructure.Migrations
{
    [DbContext(typeof(ShopContext))]
    [Migration("20261128000001_AddVoucherUsageAccount")]
    public partial class AddVoucherUsageAccount : Migration
    {
        protected override void Up(MigrationBuilder migrationBuilder) =>
            migrationBuilder.AddColumn<Guid>(name: "AccountId", table: "voucher_usages", type: "uuid", nullable: true);

        protected override void Down(MigrationBuilder migrationBuilder) =>
            migrationBuilder.DropColumn(name: "AccountId", table: "voucher_usages");
    }
}
