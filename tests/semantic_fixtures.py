"""Eight-table synthetic retail schema for domain-inference checks. No real business or personal data.

Workbook sheet k is TABLES[k-1], and Excel column cN of a sheet is that table's Nth column, so the same reference
grouping and relations can be compared against either input. The reference answers exist to compare with; they are
not the only defensible partition of these tables.
"""
import base64
from datetime import date, timedelta
from io import BytesIO
import random

from openpyxl import Workbook

CITIES = ['上海', '杭州', '南京', '苏州', '宁波']
STATUSES = ['待支付', '已支付', '已发货', '已完成', '已取消']
PAYMENTS = ['在线支付', '货到付款', '银行转账']
LEVELS = ['普通', '银卡', '金卡', '钻石']
BRANDS = ['晨风', '远山', '北岸', '南屿', '青禾']
PRODUCTS = ['保温杯', '露营灯', '折叠椅', '登山包', '冲锋衣', '头灯', '帐篷', '睡袋', '水壶', '防潮垫', '炉具', '登山杖']
WAREHOUSES = ['华东一号仓', '华东二号仓', '华南中心仓', '华北中心仓']
WAREHOUSE_TYPES = ['中心仓', '区域仓', '前置仓']
MOVE_TYPES = ['采购入库', '销售出库', '盘点调整', '调拨出库', '调拨入库', '退货入库']
SUPPLIERS = ['晨风户外用品有限公司', '远山装备制造有限公司', '北岸运动科技有限公司', '南屿旅行用品有限公司', '青禾供应链有限公司']
SETTLEMENTS = ['月结30天', '月结60天', '预付全款', '货到付款']
COOPERATION = ['合作中', '暂停合作', '已终止']
INBOUND = ['待入库', '部分入库', '全部入库', '已取消']

# (physical name, header label, MySQL column definition including its comment)
TABLES = [
    dict(name='sales_orders', label='销售订单', comment='销售订单主表，记录 C 端客户的每一笔销售交易', keys=['PRIMARY KEY (order_no)'], columns=[
        ('order_no', '订单编号', "VARCHAR(16) NOT NULL COMMENT '销售订单号，业务唯一键'"),
        ('customer_id', '客户编号', "VARCHAR(16) NOT NULL COMMENT '下单客户编号，关联 customers.customer_id'"),
        ('order_date', '下单日期', "DATE NOT NULL COMMENT '下单日期'"),
        ('order_status', '订单状态', "VARCHAR(16) NOT NULL COMMENT '订单状态：待支付/已支付/已发货/已完成/已取消'"),
        ('order_amount', '订单金额', "DECIMAL(12,2) NOT NULL COMMENT '订单应付金额，单位元'"),
        ('pay_method', '支付方式', "VARCHAR(16) NOT NULL COMMENT '支付方式'"),
        ('ship_city', '收货城市', "VARCHAR(32) NOT NULL COMMENT '收货城市'")]),
    dict(name='order_items', label='订单明细', comment='销售订单明细，一行代表订单内的一个商品行', keys=[
        'PRIMARY KEY (item_no)', 'KEY idx_order_no (order_no)',
        'CONSTRAINT fk_item_order FOREIGN KEY (order_no) REFERENCES sales_orders (order_no)'], columns=[
        ('item_no', '明细编号', "VARCHAR(20) NOT NULL COMMENT '订单明细行号，业务唯一键'"),
        ('order_no', '订单编号', "VARCHAR(16) NOT NULL COMMENT '所属销售订单号，关联 sales_orders.order_no'"),
        ('product_id', '商品编号', "VARCHAR(16) NOT NULL COMMENT '购买的商品编号，关联 products.product_id'"),
        ('buy_qty', '购买数量', "INT NOT NULL COMMENT '购买数量，单位件'"),
        ('deal_price', '成交单价', "DECIMAL(12,2) NOT NULL COMMENT '成交单价，单位元'")]),
    dict(name='customers', label='客户档案', comment='客户主数据：C 端注册客户的档案与会员信息', keys=['PRIMARY KEY (customer_id)'], columns=[
        ('customer_id', '客户编号', "VARCHAR(16) NOT NULL COMMENT '客户编号，业务唯一键'"),
        ('customer_name', '客户姓名', "VARCHAR(64) NOT NULL COMMENT '客户姓名（脱敏样本）'"),
        ('member_level', '会员等级', "VARCHAR(16) NOT NULL COMMENT '会员等级：普通/银卡/金卡/钻石'"),
        ('register_date', '注册日期', "DATE NOT NULL COMMENT '注册日期'"),
        ('city', '所属城市', "VARCHAR(32) NOT NULL COMMENT '所属城市'")]),
    dict(name='products', label='商品主数据', comment='商品主数据：SKU 级的商品档案与标价', keys=['PRIMARY KEY (product_id)'], columns=[
        ('product_id', '商品编号', "VARCHAR(16) NOT NULL COMMENT '商品编号（SKU），业务唯一键'"),
        ('product_name', '商品名称', "VARCHAR(128) NOT NULL COMMENT '商品名称'"),
        ('brand', '品牌', "VARCHAR(32) NOT NULL COMMENT '品牌'"),
        ('list_price', '标价', "DECIMAL(12,2) NOT NULL COMMENT '标价，单位元'"),
        ('shelf_status', '上下架状态', "VARCHAR(8) NOT NULL COMMENT '上下架状态：在售/下架'")]),
    dict(name='inventory_moves', label='库存流水', comment='库存流水：按商品和仓库记录的每一次库存数量变动', keys=['PRIMARY KEY (move_no)'], columns=[
        ('move_no', '流水编号', "VARCHAR(20) NOT NULL COMMENT '库存流水号，业务唯一键'"),
        ('product_id', '商品编号', "VARCHAR(16) NOT NULL COMMENT '发生变动的商品编号，关联 products.product_id'"),
        ('warehouse_id', '仓库编号', "VARCHAR(8) NOT NULL COMMENT '发生变动的仓库编号，关联 warehouses.warehouse_id'"),
        ('move_type', '变动类型', "VARCHAR(16) NOT NULL COMMENT '变动类型：采购入库/销售出库/盘点调整/调拨出库/调拨入库/退货入库'"),
        ('move_qty', '变动数量', "INT NOT NULL COMMENT '变动数量，单位件'"),
        ('move_date', '变动日期', "DATE NOT NULL COMMENT '变动日期'")]),
    dict(name='warehouses', label='仓库信息', comment='仓库主数据：物理仓储节点的基本信息', keys=['PRIMARY KEY (warehouse_id)'], columns=[
        ('warehouse_id', '仓库编号', "VARCHAR(8) NOT NULL COMMENT '仓库编号，业务唯一键'"),
        ('warehouse_name', '仓库名称', "VARCHAR(64) NOT NULL COMMENT '仓库名称'"),
        ('city', '所在城市', "VARCHAR(32) NOT NULL COMMENT '所在城市'"),
        ('warehouse_type', '仓库类型', "VARCHAR(16) NOT NULL COMMENT '仓库类型：中心仓/区域仓/前置仓'")]),
    dict(name='suppliers', label='供应商档案', comment='供应商主数据：采购供应方档案与结算条款', keys=['PRIMARY KEY (supplier_id)'], columns=[
        ('supplier_id', '供应商编号', "VARCHAR(8) NOT NULL COMMENT '供应商编号，业务唯一键'"),
        ('supplier_name', '供应商名称', "VARCHAR(128) NOT NULL COMMENT '供应商名称'"),
        ('contact_name', '联系人', "VARCHAR(32) NOT NULL COMMENT '联系人姓名（脱敏样本）'"),
        ('coop_status', '合作状态', "VARCHAR(16) NOT NULL COMMENT '合作状态：合作中/暂停合作/已终止'"),
        ('settle_cycle', '结算周期', "VARCHAR(16) NOT NULL COMMENT '结算周期'")]),
    dict(name='purchase_orders', label='采购订单', comment='采购订单：向供应商采购商品的采购单及入库进度', keys=[
        'PRIMARY KEY (po_no)', 'KEY idx_supplier (supplier_id)',
        'CONSTRAINT fk_po_supplier FOREIGN KEY (supplier_id) REFERENCES suppliers (supplier_id)'], columns=[
        ('po_no', '采购单编号', "VARCHAR(16) NOT NULL COMMENT '采购单号，业务唯一键'"),
        ('supplier_id', '供应商编号', "VARCHAR(8) NOT NULL COMMENT '供货供应商编号，关联 suppliers.supplier_id'"),
        ('product_id', '商品编号', "VARCHAR(16) NOT NULL COMMENT '采购的商品编号，关联 products.product_id'"),
        ('purchase_qty', '采购数量', "INT NOT NULL COMMENT '采购数量，单位件'"),
        ('purchase_price', '采购单价', "DECIMAL(12,2) NOT NULL COMMENT '采购单价，单位元'"),
        ('purchase_date', '采购日期', "DATE NOT NULL COMMENT '采购日期'"),
        ('inbound_status', '入库状态', "VARCHAR(16) NOT NULL COMMENT '入库状态：待入库/部分入库/全部入库/已取消'")]),
]

NAMES = [table['name'] for table in TABLES]
COLUMNS = {table['name']: [column[0] for column in table['columns']] for table in TABLES}
HEADERS = {table['name']: [column[1] for column in table['columns']] for table in TABLES}
LABELS = {table['name']: table['label'] for table in TABLES}

# Reference partition: five business domains over the eight tables.
DOMAINS = {
    'sales_orders': '交易域', 'order_items': '交易域',
    'customers': '客户域',
    'products': '商品域',
    'inventory_moves': '库存仓储域', 'warehouses': '库存仓储域',
    'suppliers': '采购供应域', 'purchase_orders': '采购供应域',
}
# Reference relations, many side first: (left table, left column, right table, right column).
RELATIONS = {
    ('order_items', 'order_no', 'sales_orders', 'order_no'),
    ('sales_orders', 'customer_id', 'customers', 'customer_id'),
    ('order_items', 'product_id', 'products', 'product_id'),
    ('inventory_moves', 'product_id', 'products', 'product_id'),
    ('inventory_moves', 'warehouse_id', 'warehouses', 'warehouse_id'),
    ('purchase_orders', 'supplier_id', 'suppliers', 'supplier_id'),
    ('purchase_orders', 'product_id', 'products', 'product_id'),
}
ORPHAN = ('sales_orders', 'SO000003', 'customer_id', 'C9999')  # one order points at a customer that does not exist


def rows(size=120, seed=20261128):
    """Deterministic synthetic rows per table; dates are real date values, amounts are two-decimal numbers."""
    rng = random.Random(seed)
    start = date(2026, 1, 4)

    def after(span):
        return start + timedelta(days=rng.randrange(0, span))

    def before(span):
        return start - timedelta(days=rng.randrange(1, span))

    def money(low, high):
        return round(rng.uniform(low, high), 2)

    orders = [('SO%06d' % index, ORPHAN[3] if ORPHAN[1] == 'SO%06d' % index else 'C%04d' % rng.randrange(1, 81),
               after(300), rng.choice(STATUSES), money(20, 5000), rng.choice(PAYMENTS), rng.choice(CITIES)) for index in range(1, size + 1)]
    items = [('LI%07d' % index, 'SO%06d' % rng.randrange(1, size + 1), 'P%04d' % rng.randrange(1, 61),
              rng.randrange(1, 5), money(15, 900)) for index in range(1, size * 3 + 1)]
    customers = [('C%04d' % index, '客户样本%04d' % index, rng.choice(LEVELS), before(1500), rng.choice(CITIES)) for index in range(1, 81)]
    products = [('P%04d' % index, rng.choice(BRANDS) + rng.choice(PRODUCTS), rng.choice(BRANDS), money(1990, 49990), rng.choice(['在售', '下架']))
                for index in range(1, 61)]
    moves = [('IM%07d' % index, 'P%04d' % rng.randrange(1, 61), 'W%03d' % rng.randrange(1, 5), rng.choice(MOVE_TYPES),
              rng.randrange(1, 200), after(300)) for index in range(1, size * 2 + 1)]
    warehouses = [('W%03d' % index, name, rng.choice(['上海', '广州', '北京']), rng.choice(WAREHOUSE_TYPES)) for index, name in enumerate(WAREHOUSES, 1)]
    suppliers = [('S%03d' % index, name, '联系人样本%d' % index, rng.choice(COOPERATION), rng.choice(SETTLEMENTS)) for index, name in enumerate(SUPPLIERS, 1)]
    purchases = [('PO%06d' % index, 'S%03d' % rng.randrange(1, 6), 'P%04d' % rng.randrange(1, 61), rng.randrange(50, 2000),
                  money(800, 25000), after(300), rng.choice(INBOUND)) for index in range(1, size + 1)]
    return dict(sales_orders=orders, order_items=items, customers=customers, products=products, inventory_moves=moves,
                warehouses=warehouses, suppliers=suppliers, purchase_orders=purchases)


def workbook_base64(size=120):
    """One sheet per table, a unique text header on row 1, real date cells, no formulas."""
    data = rows(size)
    book = Workbook()
    book.remove(book.active)
    for table in TABLES:
        sheet = book.create_sheet(table['label'])
        sheet.append(HEADERS[table['name']])
        for row in data[table['name']]:
            sheet.append(row)
    out = BytesIO()
    book.save(out)
    book.close()
    return base64.b64encode(out.getvalue()).decode()


def ddl():
    """MySQL 8 statements carrying the same names, comments and keys the workbook shows as headers."""
    statements = []
    for table in TABLES:
        columns = ',\n  '.join(column[0] + ' ' + column[2] for column in table['columns'])
        comment = table['comment'].replace("'", "''")
        statements.append('CREATE TABLE %s (\n  %s,\n  %s\n) ENGINE=InnoDB COMMENT=\'%s\'' % (table['name'], columns, ',\n  '.join(table['keys']), comment))
    return statements


SENSITIVE = ('customer_name', 'contact_name')


def discovery_policy(source_id, sample_rows=200):
    """P2 allow-list covering every fixture table; names of people stay out of profiles and probes."""
    return {source_id: dict(sample_rows=sample_rows, relations=[], tables={
        table['name']: dict(columns=COLUMNS[table['name']], profile_columns=COLUMNS[table['name']],
                            sensitive_columns=[column for column in COLUMNS[table['name']] if column in SENSITIVE])
        for table in TABLES})}
