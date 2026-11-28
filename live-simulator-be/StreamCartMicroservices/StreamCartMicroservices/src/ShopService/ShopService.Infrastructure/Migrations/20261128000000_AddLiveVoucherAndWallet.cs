using System;
using Microsoft.EntityFrameworkCore.Infrastructure;
using Microsoft.EntityFrameworkCore.Migrations;
using ShopService.Infrastructure.Data;

#nullable disable

namespace ShopService.Infrastructure.Migrations
{
    // Written by hand (no dotnet-ef here); VoucherWalletTests.Migrations_match_the_model guards the snapshot.
    [DbContext(typeof(ShopContext))]
    [Migration("20261128000000_AddLiveVoucherAndWallet")]
    public partial class AddLiveVoucherAndWallet : Migration
    {
        protected override void Up(MigrationBuilder migrationBuilder)
        {
            migrationBuilder.AddColumn<Guid>(name: "livestream_id", table: "shop_vouchers", type: "uuid", nullable: true);
            migrationBuilder.AddColumn<Guid>(name: "target_account_id", table: "shop_vouchers", type: "uuid", nullable: true);
            migrationBuilder.CreateTable(
                name: "customer_vouchers",
                columns: table => new
                {
                    Id = table.Column<Guid>(type: "uuid", nullable: false),
                    AccountId = table.Column<Guid>(type: "uuid", nullable: false),
                    VoucherId = table.Column<Guid>(type: "uuid", nullable: false),
                    ClaimedAt = table.Column<DateTime>(type: "timestamp with time zone", nullable: false),
                    UsedAt = table.Column<DateTime>(type: "timestamp with time zone", nullable: true),
                    OrderId = table.Column<Guid>(type: "uuid", nullable: true)
                },
                constraints: table => table.PrimaryKey("PK_customer_vouchers", x => x.Id));
            migrationBuilder.CreateIndex(
                name: "IX_customer_vouchers_AccountId_VoucherId",
                table: "customer_vouchers",
                columns: new[] { "AccountId", "VoucherId" },
                unique: true);
        }

        protected override void Down(MigrationBuilder migrationBuilder)
        {
            migrationBuilder.DropTable(name: "customer_vouchers");
            migrationBuilder.DropColumn(name: "livestream_id", table: "shop_vouchers");
            migrationBuilder.DropColumn(name: "target_account_id", table: "shop_vouchers");
        }
    }
}
